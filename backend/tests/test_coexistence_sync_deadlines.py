"""F7-13d6 (#1364; ADR-032, decisiones del propietario del 2026-12-06): los plazos que cierran las
sincronizaciones de una sola vez de la coexistencia fuera de la comprobación de salud, y en
`IN_PROGRESS`. PostgreSQL real con `crm_app`; los trozos y la libreta, del simulador."""

import logging
import threading
import time
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.conf import settings as django_settings
from django.core.management import call_command
from django.db import IntegrityError, connection, connections

from apps.conversations import accounts, graph, history, ingress, syncs, tasks
from apps.conversations.models import ChannelAccount, Conversation
from core.tenancy.scope import tenant_scope
from tests.meta_sim import coexistence as sim
from tests.test_coexistence_contacts_sync import send as send_book
from tests.test_coexistence_echoes import insert, talk
from tests.test_coexistence_history import customer
from tests.test_coexistence_history import send as send_chunks
from tests.test_coexistence_webhook import ask, coex
from tests.test_contacts_api import crm, real_stack
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel
from tests.test_pipelines_tables import as_migrator
from tests.test_webhook_ingress import rows

__all__ = ["channel", "crm", "real_stack", "talk"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
DAY = 86_400
EXPIRED_AUDIT = (
    "SELECT changes::text, metadata::text FROM audit_logs"
    " WHERE action = 'channel_account.sync_expired' ORDER BY occurred_at, id"
)
_0089 = import_module("apps.conversations.migrations.0089_coexistence_sync_deadlines")


def age(migrator: DB, pk: UUID, kind: str, seconds: float) -> None:
    """La petición, `seconds` atrás (sin las guardias, como el dueño del esquema)."""
    migrator.execute("ALTER TABLE channel_accounts DISABLE TRIGGER USER")
    try:
        migrator.execute(
            f"UPDATE channel_accounts SET {kind}_sync_requested_at = now()"  # noqa: S608
            " - make_interval(secs => %s) WHERE id = %s", [seconds, pk],
        )  # fmt: skip
    finally:
        migrator.execute("ALTER TABLE channel_accounts ENABLE TRIGGER USER")


def states(org: UUID, pk: UUID) -> tuple[str, str]:
    with tenant_scope(ctx(org)):
        found = ChannelAccount.objects.values_list("contacts_sync_state", "history_sync_state")
        contacts, history = found.get(pk=pk)
        return str(contacts), str(history)


def expired(migrator: DB) -> list[tuple[Any, ...]]:
    return migrator.execute(EXPIRED_AUDIT).fetchall()


def wanted(kind: str, before: str, reason: str) -> tuple[str, str]:
    return (f'{{"{kind}_sync_state": ["{before}", "EXPIRED"]}}',
            f'{{"reason": "{reason}", "sync_type": "{kind}"}}')  # fmt: skip


def number(n: int) -> dict[str, str]:
    return {"number": f"1000000000004{n:02d}", "waba": f"1000000000005{n:02d}"}


@pytest.fixture
def never_meta(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cerrar nunca vuelve a pedir una sincronización (Meta solo la admite una vez)."""

    def refused(*args: Any) -> None:
        raise AssertionError("smb_app_data")

    monkeypatch.setattr(graph, "smb_app_data", refused)


# --- La pasada propia: también las cuentas que la comprobación de salud no visita --------------


@pytest.mark.parametrize("status", ["ERROR", "DISCONNECTED"])
def test_an_account_the_health_check_skips_closes_a_stale_request_with_the_channel_off(
    status: str, orgs: dict[str, UUID], migrator: DB, settings: Any, never_meta: None
) -> None:
    settings.META_ENABLED = False  # nunca llama a Meta: ni con el canal apagado se salta
    org = orgs["A"]
    mine = coex(org, status=status, contacts_sync_state="REQUESTED", history_sync_state="REQUESTED")
    age(migrator, mine, "contacts", 7 * DAY + 60)
    age(migrator, mine, "history", 7 * DAY - 60)  # aún no
    assert tasks.close_stale_syncs() == {"accounts": 1, "closed": 1, "failed": 0}
    assert states(org, mine) == ("EXPIRED", "REQUESTED")
    assert expired(migrator) == [wanted("contacts", "REQUESTED", "NO_DATA")]
    assert tasks.close_stale_syncs() == {"accounts": 0, "closed": 0, "failed": 0}  # una vez


# --- Los dos plazos, de los ajustes, iguales en la pasada y en la comprobación de salud ---------


@pytest.mark.parametrize("path", ["sweep", "health"])
def test_both_deadlines_come_from_the_settings_and_both_paths_close_the_same_way(
    path: str, orgs: dict[str, UUID], migrator: DB, settings: Any,
    monkeypatch: pytest.MonkeyPatch, never_meta: None,
) -> None:  # fmt: skip
    settings.META_COEX_SYNC_WAIT_DAYS, settings.META_COEX_SYNC_RUN_DAYS = 2, 3  # nada fijo en 7
    monkeypatch.setattr(accounts, "health_target", lambda *a, **k: None)  # sin Meta
    org = orgs["A"]
    late = coex(org, contacts_sync_state="REQUESTED", history_sync_state="IN_PROGRESS")
    early = coex(org, **number(1), contacts_sync_state="IN_PROGRESS",
                 history_sync_state="REQUESTED")  # fmt: skip
    for pk, waited, ran in ((late, 2 * DAY + 60, 3 * DAY + 60), (early, 3 * DAY - 60, DAY)):
        age(migrator, pk, "contacts", waited)
        age(migrator, pk, "history", ran)
    if path == "sweep":
        assert tasks.close_stale_syncs()["closed"] == 2
    else:
        assert {tasks.check_account(org, pk) for pk in (late, early)} == {"SKIPPED"}
    assert states(org, late) == ("EXPIRED", "EXPIRED")
    assert states(org, early) == ("IN_PROGRESS", "REQUESTED")  # 3 días menos 1 min; 1 día
    assert expired(migrator) == [wanted("contacts", "REQUESTED", "NO_DATA"),
                                 wanted("history", "IN_PROGRESS", "STALLED")]  # fmt: skip


def test_a_request_without_its_date_falls_back_to_the_signup(
    orgs: dict[str, UUID], migrator: DB, never_meta: None
) -> None:
    """Una petición sin fecha (anterior a la `0082`) nunca queda abierta para siempre."""
    org = orgs["A"]
    mine = coex(org, history_sync_state="IN_PROGRESS")
    migrator.execute("ALTER TABLE channel_accounts DISABLE TRIGGER USER")
    try:
        migrator.execute(
            "UPDATE channel_accounts SET history_sync_requested_at = NULL,"
            " coexistence_onboarded_at = now() - interval '31 days' WHERE id = %s", [mine]
        )  # fmt: skip
    finally:
        migrator.execute("ALTER TABLE channel_accounts ENABLE TRIGGER USER")
    assert syncs.due() == [(org, mine)]
    assert tasks.close_stale_syncs()["closed"] == 1 and states(org, mine)[1] == "EXPIRED"


# --- La función de descubrimiento: solo ids, solo coexistencia viva y vencida ------------------


def test_discovery_returns_only_ids_of_live_coexistence_accounts_with_something_due(
    orgs: dict[str, UUID], migrator: DB
) -> None:
    a, b = orgs["A"], orgs["B"]
    first = coex(a, contacts_sync_state="REQUESTED")
    other = coex(b, **number(1), history_sync_state="IN_PROGRESS")
    gone = coex(a, **number(2), contacts_sync_state="REQUESTED")
    fresh = coex(a, **number(3), history_sync_state="REQUESTED", contacts_sync_state="IN_PROGRESS")
    done = coex(a, **number(4), history_sync_state="COMPLETE", contacts_sync_state="EXPIRED")
    coex(a, **number(5))  # sin pedir nada
    coex(a, **number(6), history_sync_state="REQUESTED")  # pedida ahora mismo
    for pk in (first, gone, done):
        age(migrator, pk, "contacts", 40 * DAY)
    age(migrator, other, "history", 31 * DAY)
    age(migrator, done, "history", 40 * DAY)
    age(migrator, fresh, "history", 6 * DAY)
    age(migrator, fresh, "contacts", 29 * DAY)
    migrator.execute("UPDATE channel_accounts SET deleted_at = now() WHERE id = %s", [gone])
    earlier = "coexistence_onboarded_at = coexistence_onboarded_at - interval '1 hour'"
    migrator.execute(f"UPDATE channel_accounts SET {earlier} WHERE id = %s", [other])  # noqa: S608
    assert syncs.due() == [(b, other), (a, first)]  # la más antigua primero; nada más
    raw = "SELECT * FROM public.channel_accounts_sync_due(%s::interval, %s::interval, %s)"
    with connection.cursor() as cursor:  # `crm_app` sin organización: solo la función ve
        for limit, found in ((1, 1), (0, 0), (-5, 0), (None, 0)):
            cursor.execute(raw, ["7 days", "30 days", limit])
            assert len(cursor.fetchall()) == found, limit
        for empty in ("0", None, "-3 days"):  # defensa: nunca menos de un día
            cursor.execute(raw, [empty, empty, 10])
            assert {r[1] for r in cursor.fetchall()} == {first, other, fresh}, empty
        cursor.execute("SELECT count(*) FROM channel_accounts")
        assert cursor.fetchone() == (0,)  # RLS: la tabla, sin organización, no se ve
    meta = migrator.execute(
        "SELECT p.prosecdef, pg_get_userbyid(p.proowner), p.provolatile,"
        " has_function_privilege('crm_app', p.oid, 'EXECUTE'),"
        " has_function_privilege('public', p.oid, 'EXECUTE')"
        " FROM pg_proc p WHERE p.proname = 'channel_accounts_sync_due'"
    ).fetchall()
    assert meta == [(True, "crm_migrator", "s", True, False)]


def test_a_close_touches_only_the_named_account_of_its_own_organization(
    orgs: dict[str, UUID], migrator: DB
) -> None:
    mine = coex(orgs["A"], history_sync_state="REQUESTED")
    age(migrator, mine, "history", 40 * DAY)
    with tenant_scope(ctx(orgs["B"])) as scope:  # el id de A en el scope de B: RLS
        assert syncs.close_stale(scope, mine) == 0
    assert states(orgs["A"], mine) == ("NOT_REQUESTED", "REQUESTED") and expired(migrator) == []
    sibling = coex(orgs["A"], **number(1), history_sync_state="REQUESTED")
    age(migrator, sibling, "history", 40 * DAY)
    with tenant_scope(ctx(orgs["A"])) as scope:  # solo la cuenta pedida, aunque otra venza
        assert syncs.close_stale(scope, mine) == 1
    assert states(orgs["A"], sibling)[1] == "REQUESTED" and states(orgs["A"], mine)[1] == "EXPIRED"


# --- Lo que llega tarde: los procesadores ya no lo aceptan, y nada se repite --------------------


def test_after_a_stalled_import_expires_late_chunks_and_book_items_end_ignored_once(
    orgs: dict[str, UUID], migrator: DB, never_meta: None
) -> None:
    """También es lo que hace la imagen anterior con una cuenta cerrada así (ADR-033 §7): los
    procesadores de `main` no cambian y su puerta ya excluye `EXPIRED`."""
    org = orgs["A"]
    mine = coex(org, history_sync_state="REQUESTED", contacts_sync_state="REQUESTED")
    assert send_chunks(sim.chunk(sim.conversation(1), progress=40)) == {"PROCESSED": 1}
    assert send_book(sim.contact("remove")) == {"IGNORED": 1}  # la libreta empezó
    assert states(org, mine) == ("IN_PROGRESS", "IN_PROGRESS")
    tally = "SELECT (SELECT count(*) FROM messages), (SELECT count(*) FROM history_chunks)"
    before = migrator.execute(tally).fetchone()
    for kind in syncs.KINDS:
        age(migrator, mine, kind, 30 * DAY + 60)
    assert tasks.close_stale_syncs()["closed"] == 2
    assert expired(migrator) == [wanted("contacts", "IN_PROGRESS", "STALLED"),
                                 wanted("history", "IN_PROGRESS", "STALLED")]  # fmt: skip
    migrator.execute("DELETE FROM webhook_ingress")
    assert send_chunks(sim.chunk(sim.conversation(2), order=2, progress=100)) == {"IGNORED": 1}
    assert send_book(sim.contact()) == {"IGNORED": 1}
    found = {(r["kind"], r["status"], r["ignored_reason"], r["attempts"], r["payload"])
             for r in rows(migrator).values()}  # fmt: skip
    assert found == {("history", "IGNORED", "NOT_AUTHORIZED", 1, None),
                     ("contact_sync", "IGNORED", "NOT_AUTHORIZED", 1, None)}  # fmt: skip
    assert migrator.execute("SELECT count(*) FROM webhook_failures").fetchone() == (0,)
    assert ingress.process() == {}  # final: nada se reintenta
    assert migrator.execute(tally).fetchone() == before
    assert states(org, mine) == ("EXPIRED", "EXPIRED")
    with tenant_scope(ctx(org)):
        convo = Conversation.objects.get(channel_account_id=mine)
        progress = ChannelAccount.objects.get(pk=mine).history_sync_progress
    assert progress == 40
    shape = {"origin": "HISTORY", "direction": "INBOUND", "sender_type": "CONTACT",
             "delivery_status": None, "external_message_id": "hist:wamid.LATE"}  # fmt: skip
    assert insert(org, convo, **shape) == "messages_history_guard"  # la base también


def test_an_import_closed_in_the_middle_of_a_chunk_stops_there_without_a_retry(
    orgs: dict[str, UUID], migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Con la pasada propia del historial (#1367): el hilo siguiente al cierre lo rechaza la base
    (`messages_history_guard`) y el trozo termina `IGNORED`; lo escrito antes del cierre queda."""
    org = orgs["A"]
    coex(org, history_sync_state="REQUESTED")
    real, calls = history._thread, []

    def closing(*args: Any) -> int:
        calls.append(1)
        if len(calls) == 2:  # la pasada de los plazos cierra la cuenta entre dos hilos
            migrator.execute("UPDATE channel_accounts SET history_sync_state = 'EXPIRED'")
        return real(*args)

    monkeypatch.setattr(history, "_thread", closing)
    chunk = sim.chunk(customer("51900000021", 1), customer("51900000022", 2))
    assert send_chunks(chunk) == {"IGNORED": 1}
    ((status, reason, attempts),) = {(r["status"], r["ignored_reason"], r["attempts"])
                                     for r in rows(migrator).values()}  # fmt: skip
    assert (status, reason, attempts) == ("IGNORED", "NOT_AUTHORIZED", 1)
    tally = (
        "SELECT (SELECT count(*) FROM conversations), (SELECT count(*) FROM history_chunks),"
        " (SELECT count(*) FROM webhook_failures)"
    )
    assert migrator.execute(tally).fetchone() == (1, 0, 0)  # solo el primer hilo
    assert ingress.process() == {}


@pytest.mark.parametrize(
    ("name", "state"),
    [("messages_history_guard", "REQUESTED"), ("messages_history_guard_probe", "EXPIRED")],
)
def test_any_other_refusal_of_a_thread_stays_a_failure_that_is_retried(
    name: str, state: str, orgs: dict[str, UUID], migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """«otra» es un error real de PostgreSQL (F7-13d8, revisión de #1378) de una restricción cuyo
    nombre y texto contienen el de la guardia: solo la igualdad del nombre la distingue."""
    mine = coex(orgs["A"], history_sync_state="REQUESTED")
    refused = IntegrityError("x")
    cause = Exception()
    cause.diag = SimpleNamespace(constraint_name=name)  # type: ignore[attr-defined]  # psycopg
    refused.__cause__ = cause

    def failing(*args: Any) -> int:
        if state == "EXPIRED":
            migrator.execute("UPDATE channel_accounts SET history_sync_state = 'EXPIRED'")
            with connection.cursor() as cursor:  # como `crm_app`, en la transacción del hilo
                cursor.execute(f"CREATE TEMP TABLE probe (v int CONSTRAINT {name} CHECK (v > 0))")
                cursor.execute("INSERT INTO probe VALUES (0)")
        raise refused

    monkeypatch.setattr(history, "_thread", failing)
    assert send_chunks(sim.chunk(sim.conversation(1))) == {"FAILED": 1}
    assert states(orgs["A"], mine)[1] == state


# --- Concurrencia: una sola vez, y nunca encima de un trozo que termina ------------------------


def _in_thread(target: Any, out: list[Any]) -> threading.Thread:
    def run() -> None:
        try:
            out.append(target())
        finally:
            connections.close_all()

    return threading.Thread(target=run)


def test_two_passes_at_once_close_each_sync_once(
    orgs: dict[str, UUID], migrator: DB, never_meta: None
) -> None:
    mine = coex(orgs["A"], history_sync_state="REQUESTED", contacts_sync_state="IN_PROGRESS")
    age(migrator, mine, "history", 8 * DAY)
    age(migrator, mine, "contacts", 31 * DAY)
    out: list[Any] = []
    workers = [_in_thread(syncs.sweep, out) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert sum(r["closed"] for r in out) == 2 and len(expired(migrator)) == 2
    assert states(orgs["A"], mine) == ("EXPIRED", "EXPIRED")


def test_a_chunk_that_completes_while_the_pass_waits_is_never_expired(
    orgs: dict[str, UUID], migrator: DB, never_meta: None
) -> None:
    """Como `history._finish`: con la cuenta bloqueada pasa a `COMPLETE`; la pasada espera el
    bloqueo y, al volver a mirar la fila, ya no hay nada que cerrar."""
    mine = coex(orgs["A"], history_sync_state="IN_PROGRESS")
    age(migrator, mine, "history", 31 * DAY)
    out: list[Any] = []
    worker = _in_thread(syncs.sweep, out)
    with migrator.transaction():
        migrator.execute("SELECT 1 FROM channel_accounts WHERE id = %s FOR NO KEY UPDATE", [mine])
        migrator.execute("UPDATE channel_accounts SET history_sync_state = 'COMPLETE',"
                         " history_sync_progress = 100 WHERE id = %s", [mine])  # fmt: skip
        worker.start()
        time.sleep(1)
        assert worker.is_alive()  # espera el bloqueo
    worker.join()
    assert out == [{"accounts": 1, "closed": 0, "failed": 0}]
    assert states(orgs["A"], mine) == ("NOT_REQUESTED", "COMPLETE") and expired(migrator) == []


def test_one_failing_account_does_not_stop_the_pass_and_only_its_type_is_logged(
    orgs: dict[str, UUID], migrator: DB, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    caplog.set_level(logging.INFO)
    bad = coex(orgs["A"], history_sync_state="REQUESTED")
    good = coex(orgs["B"], **number(1), history_sync_state="REQUESTED")
    for pk in (bad, good):
        age(migrator, pk, "history", 8 * DAY)
    real = syncs.close_stale

    def flaky(scope: Any, account_id: UUID) -> int:
        if account_id == bad:
            raise RuntimeError(str(account_id))
        return real(scope, account_id)

    monkeypatch.setattr(syncs, "close_stale", flaky)
    assert tasks.close_stale_syncs() == {"accounts": 2, "closed": 1, "failed": 1}
    assert states(orgs["B"], good)[1] == "EXPIRED" and states(orgs["A"], bad)[1] == "REQUESTED"
    failed = [r for r in caplog.records if "sync_close_failed" in r.getMessage()]
    assert len(failed) == 1 and str(bad) not in caplog.text and "RuntimeError" in caplog.text


def test_the_pass_runs_hourly_on_the_default_queue() -> None:
    beat = django_settings.CELERY_BEAT_SCHEDULE["conversations.close_stale_syncs"]
    assert (beat["task"], beat["schedule"]) == ("conversations.close_stale_syncs", 3600.0)
    assert "conversations.close_stale_syncs" not in django_settings.CELERY_TASK_ROUTES  # no `media`


# --- La migración: solo un paso más, y volver atrás deja el cuerpo exacto de la `0082` ----------


def test_rolling_back_restores_the_exact_previous_guards_and_drops_the_discovery(
    migrator: DB,
) -> None:
    sql = (
        "SELECT p.proname, p.prosrc, p.prosecdef, p.proconfig::text FROM pg_proc p"
        " WHERE p.proname IN ('channel_accounts_contacts_sync_guard',"
        " 'channel_accounts_history_sync_guard') ORDER BY 1"
    )
    exists = "SELECT to_regprocedure('public.channel_accounts_sync_due(interval,interval,integer)')"
    now = migrator.execute(sql).fetchall()
    with as_migrator():
        call_command("migrate", "conversations", _0089.Migration.dependencies[0][1], verbosity=0)
        old = migrator.execute(sql).fetchall()
        gone = migrator.execute(exists).fetchone()
        call_command("migrate", verbosity=0)
    assert migrator.execute(sql).fetchall() == now and gone == (None,)
    assert migrator.execute(exists).fetchone() != (None,)
    for (name, source, definer, config), (_, before, *rest), kind in zip(
        now, old, ("contacts", "history"), strict=True
    ):
        previous = _0089._0082.GUARD.format(k=kind, steps=_0089._0082.STEPS[kind])
        assert before == previous.split("$fn$")[1], name  # el cuerpo de la `0082`, tal cual
        assert source.replace(_0089.STEP, "") == before and source != before  # solo el paso
        assert rest == [definer, config] and definer is False  # INVOKER, `search_path` fijo


# --- Pendientes de la revisión de #1365 que caben aquí (M15, M16, M21, N7) ----------------------


def test_the_import_cap_counts_only_contacts_this_account_imported(
    talk: SimpleNamespace, migrator: DB
) -> None:
    """`history._imported`: ni el contacto en vivo de la cuenta (otro origen) ni el que importó otra
    cuenta de la organización cuentan para su tope (M15, M16)."""
    org, scope = talk.crm.a, ctx(talk.crm.a)
    ask(migrator.execute)  # el historial de la cuenta de `talk`, pedido
    second = coex(org, **number(1), history_sync_state="REQUESTED")
    for pk, phone in ((second, "51900000011"), (talk.account, "51900000012")):
        chunk = sim.chunk(customer(phone, 1))
        assert history.receive(scope, pk, "history", chunk, 1) == ("PROCESSED", None)
    with tenant_scope(scope):
        assert Conversation.objects.filter(channel_account_id=talk.account).count() == 2
        assert history._imported(scope, talk.account) == history._imported(scope, second) == 1


@pytest.mark.parametrize(
    ("outcome", "noted"),
    [("APP_LEFT", True), ("APP_UNKNOWN", True), ("SKIPPED", True), ("UNAVAILABLE", True),
     ("ERROR", True), ("OK", False), ("REJECTED", False), ("KEPT", False), ("APP_GONE", False)],
)  # fmt: skip
def test_a_health_check_that_did_not_finish_keeps_its_turn_in_the_queue(
    outcome: str, noted: bool, orgs: dict[str, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """F7b-06h: lo que no guarda la hora de la comprobación anota el intento (M21, N7)."""
    pair = (orgs["A"], UUID(int=1))
    attempts: list[tuple[UUID, UUID]] = []
    monkeypatch.setattr(tasks, "health_due", lambda *a: [pair])
    monkeypatch.setattr(tasks, "check_account", lambda *a: outcome)
    monkeypatch.setattr(tasks, "_attempted", lambda *a: attempts.append(a))
    assert tasks.healthcheck_accounts() == {outcome: 1}
    assert attempts == [pair] * noted
