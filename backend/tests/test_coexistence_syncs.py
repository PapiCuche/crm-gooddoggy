"""F7-13d2 (#1322; ADR-032 §2.6, E2 de D-COEX-02, D-COEX-03): las dos sincronizaciones de una sola
vez de la coexistencia contra la Graph API falsa, con PostgreSQL y `crm_app`."""

import datetime as dt
import logging
import threading
import time
from types import SimpleNamespace
from typing import Any, TypedDict
from uuid import UUID

import psycopg
import pytest
from django.db import IntegrityError, connection, connections, transaction
from django.utils import timezone

from apps.conversations import coexistence, syncs, tasks
from core import http
from core.api.step_up import STEP_UP_REQUIRED
from core.tenancy.scope import tenant_scope
from tests.meta_sim.graph import TEST_TOKEN, FakeGraph
from tests.meta_sim.webhooks import PHONE_NUMBER_ID
from tests.test_channel_accounts import crm, meta, real_stack, run
from tests.test_channel_accounts_api import signed
from tests.test_coexistence_signup import BASE, BODY, CODE, COUNTS, begin, code, coex, signup
from tests.test_coexistence_webhook import account
from tests.test_member_branch import DENIED
from tests.test_memberships import ctx
from tests.test_self_context import reply
from tests.test_self_context import signed as plain

__all__ = ["coex", "crm", "meta", "real_stack"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]


class Flags(TypedDict, total=False):
    sync_contacts: bool
    sync_history: bool


BOTH: Flags = {"sync_contacts": True, "sync_history": True}
SYNC_REFUSED = (403, "CHANNEL_SYNC_NOT_ALLOWED")  # F7-13e2: solo tras `channels.manage`
STATES = "SELECT contacts_sync_state, history_sync_state FROM channel_accounts"
SMB = f"/v23.0/{PHONE_NUMBER_ID}/smb_app_data"


@pytest.fixture
def on(coex: FakeGraph, settings: Any) -> FakeGraph:
    settings.META_COEX_HISTORY_SYNC_ALLOWED = settings.META_COEX_CONTACTS_SYNC_ALLOWED = True
    return coex


def asked(meta: FakeGraph) -> int:
    return sum(c["path"] == SMB for c in meta.calls)


def wanted(migrator: DB) -> list[dict[str, Any]]:
    """Las tareas que encolaría el outbox, una por evento `sync_wanted` (el handler, de verdad)."""
    found = migrator.execute(
        "SELECT id, organization_id FROM outbox_events WHERE event_type = %s ORDER BY id",
        [syncs.WANTED],
    ).fetchall()
    queued: list[dict[str, Any]] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tasks.request_sync, "apply_async", lambda kwargs: queued.append(kwargs))
        for event, org in found:
            tasks.sync_event.apply(kwargs={"event_id": str(event), "organization_id": str(org)})
    return queued


def account_id(migrator: DB) -> UUID:
    found: UUID = migrator.execute("SELECT id FROM channel_accounts").fetchone()[0]  # type: ignore[index]
    return found


def audits(migrator: DB) -> list[tuple[Any, ...]]:
    return migrator.execute(
        "SELECT action, changes::text, metadata::text FROM audit_logs"
        " WHERE action LIKE 'channel_account.sync_%' ORDER BY occurred_at, id"
    ).fetchall()


def connected(crm: SimpleNamespace, **flags: bool) -> UUID:
    made = run(crm.a, crm.ana, coexistence.connect, code=CODE, **BODY | flags)
    return made[0].pk  # type: ignore[no-any-return]


# --- Antes de Meta: el ajuste, el Owner y el segundo factor -----------------------------------


@pytest.mark.parametrize(
    ("who", "flags", "off"),
    [("ana", {"sync_history": True}, "META_COEX_HISTORY_SYNC_ALLOWED"),
     ("ana", {"sync_contacts": True}, "META_COEX_CONTACTS_SYNC_ALLOWED"),
     ("vera", {"sync_history": True}, None)],  # vera: `channels.manage`, pero no es Owner
)  # fmt: skip
def test_a_sync_without_its_setting_or_an_owner_is_refused_before_meta_and_stores_nothing(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB, settings: Any, who: str,
    flags: Flags, off: str | None,
) -> None:  # fmt: skip
    if off:
        setattr(settings, off, False)
    assert code(signup(signed(getattr(crm, who)), **flags)) == SYNC_REFUSED
    assert code(signup(plain(crm.ana), state="x", **BOTH)) == (403, STEP_UP_REQUIRED)
    assert on.calls == [] and migrator.execute(COUNTS).fetchone() == (0, 0)
    assert migrator.execute("SELECT count(*) FROM outbox_events").fetchone() == (0,)
    assert signup(signed(crm.ana), sync_history="yes").status_code == 400  # solo un booleano


def test_get_offers_each_sync_with_the_same_rule_the_signup_applies(
    crm: SimpleNamespace, on: FakeGraph, settings: Any
) -> None:
    """F7-13e2: la pantalla solo ofrece lo que el alta aceptaría (el mismo `_may`); el alta lo
    vuelve a comprobar. Leer no pide el segundo factor: sin él, el alta sigue pidiéndolo."""

    def offered(who: str) -> tuple[bool, bool]:
        found = plain(getattr(crm, who)).get(BASE).json()
        return found["sync_contacts"], found["sync_history"]

    assert offered("ana") == (True, True)
    assert offered("vera") == (True, False)  # `channels.manage` sin el rol Owner
    assert code(signup(plain(crm.ana), state="x", sync_history=True)) == (403, STEP_UP_REQUIRED)
    assert code(signup(signed(crm.vera), sync_history=True)) == SYNC_REFUSED  # oculto y rechazado
    assert reply(signup(signed(crm.sam), state="x", sync_history=True)) == DENIED  # sin el permiso
    settings.META_COEX_HISTORY_SYNC_ALLOWED = False
    assert offered("ana") == (True, False)
    settings.META_COEX_CONTACTS_SYNC_ALLOWED = False
    assert offered("ana") == (False, False)
    settings.META_COEX_HISTORY_SYNC_ALLOWED = True
    assert offered("ana") == (False, True)  # cada uno, con su propio ajuste
    assert on.calls == []


def test_the_window_end_is_shown_from_the_signup_and_only_in_coexistence(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB, settings: Any
) -> None:
    """F7-13e2: `sync_window_ends_at` = el alta + 24 h, solo para mostrar; y `start/` da la versión
    de la Graph API del backend para el SDK."""
    was = settings.META_GRAPH_VERSION
    for version in (was, "v31.5"):
        settings.META_GRAPH_VERSION = version
        assert begin(signed(crm.ana)).json()["graph_version"] == version
    settings.META_GRAPH_VERSION = was  # la Graph API falsa contesta en la de siempre
    mine = connected(crm)
    cloud = account(crm.a, "100000000000999", "200000000000999")
    onboarded = migrator.execute(
        "SELECT coexistence_onboarded_at FROM channel_accounts WHERE id = %s", [mine]
    ).fetchone()[0]  # type: ignore[index]
    shown = {
        row["id"]: row["sync_window_ends_at"]
        for row in plain(crm.ana).get("/api/v1/o/org-a/channels/").json()["results"]
    }
    ends = dt.datetime.fromisoformat(shown[str(mine)])
    assert ends == onboarded + dt.timedelta(hours=24) and shown[str(cloud)] is None


# --- Una vez por tipo, marcada antes de llamar ------------------------------------------------


def test_each_chosen_sync_is_asked_once_and_a_redelivery_or_second_request_never_calls_again(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        made = signup(signed(crm.ana), **BOTH)
        assert made.status_code == 201
        queued = wanted(migrator)
        assert [q["kind"] for q in queued] == ["contacts", "history"]
        assert {q["requested_by"] for q in queued} == {str(crm.ana.pk)}
        for again in (queued, queued):  # la segunda vuelta: una redelivery o un reintento
            for kwargs in again:
                tasks.request_sync.run(**kwargs)
    assert on.syncs == [(PHONE_NUMBER_ID, "smb_app_state_sync"), (PHONE_NUMBER_ID, "history")]
    assert asked(on) == 2 and migrator.execute(STATES).fetchall() == [("REQUESTED", "REQUESTED")]
    who = migrator.execute(
        "SELECT contacts_sync_requested_by, history_sync_requested_by,"
        " contacts_sync_requested_at IS NOT NULL AND history_sync_requested_at IS NOT NULL"
        " FROM channel_accounts"
    ).fetchone()
    assert who == (crm.ana.pk, crm.ana.pk, True)
    assert [a[0] for a in audits(migrator)] == ["channel_account.sync_requested"] * 2
    seen = (
        str(audits(migrator))
        + caplog.text
        + str(migrator.execute("SELECT payload::text FROM outbox_events").fetchall())
    )
    assert TEST_TOKEN not in seen and on.app_secret not in seen
    view = signed(crm.ana).get(f"/api/v1/o/org-a/channels/{account_id(migrator)}/").json()
    shown = {k: view[k] for k in ("connection_mode", "contacts_sync_state", "history_sync_state",
                                  "history_sync_progress")}  # fmt: skip
    assert shown == {"connection_mode": "COEXISTENCE", "contacts_sync_state": "REQUESTED",
                     "history_sync_state": "REQUESTED", "history_sync_progress": 0}  # fmt: skip


def test_late_the_task_expires_without_calling_and_nothing_else_reopens_it(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB
) -> None:
    mine = connected(crm, **BOTH)
    queued = wanted(migrator)
    migrator.execute("UPDATE channel_accounts SET coexistence_onboarded_at = now()"
                     " - interval '24 hours 1 second'")  # fmt: skip
    for kwargs in queued * 2:
        tasks.request_sync.run(**kwargs)
    assert asked(on) == 0 and migrator.execute(STATES).fetchall() == [("EXPIRED", "EXPIRED")]
    assert [(a[0], '"LATE"' in a[2]) for a in audits(migrator)] == [
        ("channel_account.sync_expired", True)] * 2  # fmt: skip
    assert syncs.request(crm.a, mine, "history", crm.ana.pk) == "SKIPPED"


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [("cut_after", "UNAVAILABLE"), ("timeout_after", "UNAVAILABLE"), ("cut", "UNAVAILABLE"),
     ("server", "UNAVAILABLE"), ("rate_limit", "UNAVAILABLE"), ("token", "TOKEN_REJECTED"),
     ("off_app", "REJECTED")],
)  # fmt: skip
def test_any_failure_stays_requested_audited_with_a_code_and_is_never_retried(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB, monkeypatch: pytest.MonkeyPatch,
    outcome: str, reason: str,
) -> None:  # fmt: skip
    mine, real, retries = connected(crm, sync_history=True), http.request, list[bool]()

    def spy(method: str, url: str, **options: Any) -> Any:
        retries.append(options.get("retry", True))
        return real(method, url, **options)

    monkeypatch.setattr(http, "request", spy)
    if outcome == "off_app":
        on.on_biz_app.clear()
    else:
        on.then(outcome)
    for _ in range(2):
        found = syncs.request(crm.a, mine, "history", crm.ana.pk)
        assert found in (reason, "SKIPPED")
    assert asked(on) == 1 and retries == [False]  # sin reintentos de `core.http` ni de la tarea
    assert migrator.execute(STATES).fetchall() == [("NOT_REQUESTED", "REQUESTED")]
    assert [a[0] for a in audits(migrator)] == ["channel_account.sync_requested",
                                                "channel_account.sync_failed"]  # fmt: skip
    assert f'"reason": "{reason}"' in audits(migrator)[1][2]
    assert on.syncs == ([(PHONE_NUMBER_ID, "history")] if outcome.endswith("_after") else [])


def test_two_tasks_at_once_call_meta_once(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine, may = connected(crm, sync_history=True), syncs._may
    start, outcome = threading.Barrier(2, timeout=10), list[str]()

    def slow(*args: Any) -> bool:
        time.sleep(0.3)  # con la cuenta bloqueada: sin el bloqueo, las dos la verían libre
        return may(*args)

    monkeypatch.setattr(syncs, "_may", slow)

    def task() -> None:
        try:
            start.wait()
            outcome.append(syncs.request(crm.a, mine, "history", crm.ana.pk))
        finally:
            connections.close_all()

    pair = [threading.Thread(target=task) for _ in range(2)]
    for thread in pair:
        thread.start()
    for thread in pair:
        thread.join(20)
    assert sorted(outcome) == ["REQUESTED", "SKIPPED"] and asked(on) == 1


def test_another_organization_a_setting_turned_off_or_a_former_owner_never_call(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB, settings: Any
) -> None:
    mine = connected(crm, **BOTH)
    assert syncs.request(crm.b, mine, "history", crm.ana.pk) == "SKIPPED"  # no existe en B
    assert syncs.request(crm.a, mine, "history", crm.vera.pk) == "SKIPPED"  # no es Owner
    assert syncs.request(crm.a, mine, "bogus", crm.ana.pk) == "SKIPPED"
    settings.META_COEX_HISTORY_SYNC_ALLOWED = settings.META_COEX_CONTACTS_SYNC_ALLOWED = False
    for kind in syncs.KINDS:
        assert syncs.request(crm.a, mine, kind, crm.ana.pk) == "SKIPPED"
    assert asked(on) == 0 and audits(migrator) == []
    assert migrator.execute(STATES).fetchall() == [("NOT_REQUESTED", "NOT_REQUESTED")]


# --- El plazo que cierra una petición sin datos -------------------------------------------------


def test_a_request_without_data_closes_after_the_wait_in_the_health_pass(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB
) -> None:
    mine = connected(crm, **BOTH)
    for kwargs in wanted(migrator):
        tasks.request_sync.run(**kwargs)
    tasks.check_account(crm.a, mine)
    assert migrator.execute(STATES).fetchall() == [("REQUESTED", "REQUESTED")]  # aún no
    migrator.execute("UPDATE channel_accounts SET contacts_sync_state = 'IN_PROGRESS'")
    migrator.execute("ALTER TABLE channel_accounts DISABLE TRIGGER USER")  # solo para envejecer
    try:
        migrator.execute(
            "UPDATE channel_accounts SET history_sync_requested_at = now() - interval '7 days 1 s',"
            " contacts_sync_requested_at = now() - interval '8 days'"
        )
    finally:
        migrator.execute("ALTER TABLE channel_accounts ENABLE TRIGGER USER")
    tasks.check_account(crm.a, mine)
    tasks.check_account(crm.a, mine)
    assert migrator.execute(STATES).fetchall() == [("IN_PROGRESS", "EXPIRED")]  # con datos sigue
    closed = [a for a in audits(migrator) if a[0] == "channel_account.sync_expired"]
    assert closed == [("channel_account.sync_expired",
                       '{"history_sync_state": ["REQUESTED", "EXPIRED"]}',
                       '{"reason": "NO_DATA", "sync_type": "history"}')]  # fmt: skip


# --- La base guarda las transiciones y quién pidió ---------------------------------------------


def moved(org: UUID, pk: UUID, sets: str, *args: Any) -> str | None:
    """Un `UPDATE` crudo como `crm_app`; la restricción que lo rechaza, o `None`."""
    with tenant_scope(ctx(org)):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(f"UPDATE channel_accounts SET {sets} WHERE id = %s", [*args, pk])  # noqa: S608
        except IntegrityError as error:
            return str(error.__cause__.diag.constraint_name)  # type: ignore[union-attr]
    return None


STAMP = "history_sync_requested_by = gen_random_uuid(), history_sync_requested_at = now()"


def test_the_database_keeps_history_transitions_forward_and_who_asked_fixed(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB
) -> None:
    guard, org = "channel_accounts_history_sync_guard", crm.a
    mine = connected(crm)
    state = "history_sync_state = %s"
    for refused in ("IN_PROGRESS", "COMPLETE", "DECLINED"):  # sin pedir, nada avanza
        assert moved(org, mine, state, refused) == guard, refused
    assert moved(org, mine, state, "REQUESTED") == guard  # sin quién ni cuándo
    for half in ("history_sync_requested_at = now()", "history_sync_requested_by = %s"):
        assert moved(org, mine, f"{state}, {half}", "REQUESTED", *[crm.a] * ("%s" in half)) == guard
    assert moved(org, mine, STAMP) == guard  # quién, sin pedir
    assert moved(org, mine, f"{state}, {STAMP}", "REQUESTED") is None
    assert moved(org, mine, STAMP) == guard  # quién y cuándo no cambian después
    assert moved(org, mine, "history_sync_requested_at = NULL") == guard
    for back in ("NOT_REQUESTED", "REQUESTED"):
        assert moved(org, mine, f"{state}, {STAMP}", back) == guard
    assert moved(org, mine, state, "IN_PROGRESS") is None
    assert moved(org, mine, state, "REQUESTED") == guard
    assert moved(org, mine, f"{state}, {STAMP}", "EXPIRED") == guard  # F7-13d6: sin quién ni cuándo
    assert moved(org, mine, state, "DECLINED") is None
    for back in ("NOT_REQUESTED", "REQUESTED", "IN_PROGRESS", "COMPLETE", "EXPIRED"):
        assert moved(org, mine, state, back) == guard, back  # `DECLINED` es final
    contacts = "contacts_sync_state = %s, contacts_sync_requested_by = gen_random_uuid(),"
    assert moved(org, mine, contacts + " contacts_sync_requested_at = now()", "REQUESTED") is None
    assert moved(org, mine, "contacts_sync_state = 'EXPIRED'") is None  # el plazo la cierra
    assert moved(org, mine, "contacts_sync_state = 'COMPLETE'") == (
        "channel_accounts_contacts_sync_guard")  # fmt: skip
    found = migrator.execute(
        "SELECT p.prosecdef, t.tgattr::text FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid"
        " WHERE t.tgname IN ('channel_accounts_history_sync_guard',"
        " 'channel_accounts_contacts_sync_guard')"
    ).fetchall()
    assert found == [(False, "")] * 2  # INVOKER y `BEFORE UPDATE` sin `OF`


def test_a_row_is_born_unasked_and_the_previous_image_writes_still_pass(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB
) -> None:
    """ADR-033 §7: la imagen anterior inserta sin nombrar las columnas nuevas y nunca pide."""
    mine = connected(crm)
    names = migrator.execute(
        "SELECT string_agg(quote_ident(column_name), ', ') FROM information_schema.columns"
        " WHERE table_name = 'channel_accounts' AND column_name NOT IN ('id',"
        " 'external_account_id') AND column_name NOT LIKE '%%_sync_requested_%%'"
    ).fetchone()[0]  # type: ignore[index]
    with tenant_scope(ctx(crm.a)), connection.cursor() as cursor:
        cursor.execute("UPDATE channel_accounts SET deleted_at = now() WHERE id = %s", [mine])
        cursor.execute(
            f"INSERT INTO channel_accounts (id, external_account_id, {names})"  # noqa: S608
            f" SELECT gen_random_uuid(), '100000000000071', {names} FROM channel_accounts"
            " WHERE id = %s", [mine],
        )  # fmt: skip
    for born in ({"history_sync_state": "REQUESTED"}, {"history_sync_requested_by": crm.ana.pk},
                 {"contacts_sync_requested_at": timezone.now()}):  # fmt: skip
        with pytest.raises(IntegrityError) as refused:
            account(crm.a, "100000000000073", "100000000000074", connection_mode="COEXISTENCE",
                    coexistence_onboarded_at=timezone.now(), **born)  # fmt: skip
        name = refused.value.__cause__.diag.constraint_name  # type: ignore[union-attr]
        assert name.endswith("_sync_guard"), born


# --- F7-13d5: las pruebas de la revisión de #1352 (mataban mutantes que las de arriba no) --------

ALL = ("NOT_REQUESTED", "REQUESTED", "IN_PROGRESS", "COMPLETE", "DECLINED", "EXPIRED")
STEPS = {
    "contacts": {("NOT_REQUESTED", "REQUESTED"), ("NOT_REQUESTED", "DECLINED"),
                 ("NOT_REQUESTED", "EXPIRED"), ("REQUESTED", "IN_PROGRESS"),
                 ("REQUESTED", "COMPLETE"), ("REQUESTED", "EXPIRED"), ("IN_PROGRESS", "COMPLETE"),
                 ("IN_PROGRESS", "EXPIRED")},  # F7-13d6 (0088): solo este paso más
    "history": {("NOT_REQUESTED", "REQUESTED"), ("NOT_REQUESTED", "EXPIRED"),
                ("REQUESTED", "IN_PROGRESS"), ("REQUESTED", "COMPLETE"), ("REQUESTED", "DECLINED"),
                ("REQUESTED", "EXPIRED"), ("IN_PROGRESS", "COMPLETE"), ("IN_PROGRESS", "DECLINED"),
                ("IN_PROGRESS", "EXPIRED")},  # F7-13d6 (0088): solo este paso más
}  # fmt: skip


def forced(migrator: DB, pk: UUID, kind: str, state: str) -> bool:
    """Pone la cuenta en `state` sin la guardia (como el propietario del esquema), con quién y
    cuándo si se llegó pasando por `REQUESTED`. Devuelve si los lleva."""
    stamped = state not in ("NOT_REQUESTED", "EXPIRED") and (kind, state) != (
        "contacts",
        "DECLINED",
    )
    stamp = "gen_random_uuid(), now()" if stamped else "NULL, NULL"
    migrator.execute("ALTER TABLE channel_accounts DISABLE TRIGGER USER")
    try:
        migrator.execute(
            f"UPDATE channel_accounts SET ({kind}_sync_state, {kind}_sync_requested_by,"  # noqa: S608
            f" {kind}_sync_requested_at) = (%s, {stamp}) WHERE id = %s", [state, pk]
        )  # fmt: skip
    finally:
        migrator.execute("ALTER TABLE channel_accounts ENABLE TRIGGER USER")
    return stamped


@pytest.mark.parametrize("kind", syncs.KINDS)
def test_every_transition_as_crm_app_and_who_asked_never_changes_alone(
    kind: str, crm: SimpleNamespace, on: FakeGraph, migrator: DB
) -> None:
    mine, allowed, guard = connected(crm), set(), f"channel_accounts_{kind}_sync_guard"
    stamp = f", {kind}_sync_requested_by = gen_random_uuid(), {kind}_sync_requested_at = now()"
    for source in ALL:
        if forced(migrator, mine, kind, source):  # solo quién pidió, sin otro cambio (D4)
            assert moved(crm.a, mine, f"{kind}_sync_requested_by = gen_random_uuid()") == guard
        for target in (t for t in ALL if t != source):
            forced(migrator, mine, kind, source)
            sets = f"{kind}_sync_state = %s" + stamp * (target == "REQUESTED")
            if moved(crm.a, mine, sets, target) is None:
                allowed.add((source, target))
    assert allowed == STEPS[kind]  # p. ej., ninguna vuelta atrás (D6)


@pytest.mark.parametrize("how", ["SUSPENDED", "inactive_user"])
def test_an_owner_suspended_or_deactivated_before_the_task_never_calls(
    how: str, crm: SimpleNamespace, on: FakeGraph, migrator: DB
) -> None:
    connected(crm, sync_history=True)
    if how == "SUSPENDED":  # A1: la membresía tiene que seguir activa
        migrator.execute("UPDATE organization_memberships SET status = 'SUSPENDED'"
                         " WHERE user_id = %s", [crm.ana.pk])  # fmt: skip
    else:  # A2: y la persona también
        migrator.execute("UPDATE users SET is_active = false WHERE id = %s", [crm.ana.pk])
    for kwargs in wanted(migrator):
        tasks.request_sync.run(**kwargs)
    assert asked(on) == 0
    assert migrator.execute(STATES).fetchall() == [("NOT_REQUESTED", "NOT_REQUESTED")]


def test_the_24_hour_window_is_read_on_the_database_clock(
    crm: SimpleNamespace, on: FakeGraph, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = connected(crm, sync_history=True)
    later = timezone.now() + dt.timedelta(days=3)  # el reloj del worker adelantado (A7)
    monkeypatch.setattr(timezone, "now", lambda: later)
    assert syncs.request(crm.a, mine, "history", crm.ana.pk) == "REQUESTED"
    assert asked(on) == 1
