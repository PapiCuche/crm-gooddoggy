"""F7-13d3 (revisión de #1323): el WABA de una cuenta viva de WhatsApp es de una sola organización
en cualquier modo (`channel_accounts_waba_owner_ex`, migración `0083`), el mismo cerrojo por WABA
en las dos altas y la rotación por token pegado, cerrada a la coexistencia. PostgreSQL real con
`crm_app` y la Graph API simulada."""

import importlib
import threading
import time
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from django.core.exceptions import ObjectDoesNotExist
from django.core.management import call_command
from django.db import OperationalError, connections

from apps.access.selectors import AccessDenied
from apps.conversations import accounts, coexistence, graph
from apps.conversations.models import WABA_OWNER
from tests.conftest import migrator_conninfo
from tests.meta_sim.graph import FakeGraph
from tests.meta_sim.webhooks import PHONE_NUMBER_ID, WABA_ID
from tests.test_channel_accounts import (
    NEW_TOKEN,
    SECOND,
    connect,
    crm,
    everything,
    meta,
    real_stack,
    run,
)
from tests.test_channel_accounts_api import BASE, signed
from tests.test_coexistence_signup import COEXIST, COUNTS, coex, inside_alone
from tests.test_member_branch import DENIED
from tests.test_pipelines_tables import as_migrator
from tests.test_self_context import NOT_FOUND, reply
from tests.test_social_page_owner import INSERT as OLD_WRITE  # la forma de la imagen anterior
from tests.test_social_page_owner import app
from tests.test_team_writes import send

__all__ = ["coex", "crm", "meta", "real_stack"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
AT = "2026-12-06T00:00:00Z"
OTHER_WABA = "100000000000099"


@pytest.fixture
def both(coex: FakeGraph) -> FakeGraph:
    """`coex`, con un código de alta por organización y número (`connect_as`)."""
    coex.codes |= {f"sim-code-{o}{n}": "valid" for o in "ab" for n in (PHONE_NUMBER_ID, SECOND)}
    return coex


def connect_as(crm: SimpleNamespace, mode: str, org: str, number: str) -> Any:
    """Conecta `number` del WABA de siempre en `org`, con token pegado o en coexistencia."""
    if mode == "CLOUD_API":
        return connect(crm, org, phone_number_id=number)[0]
    who = (crm.a, crm.ana) if org == "a" else (crm.b, crm.luis)
    body: dict[str, Any] = {"name": "T", "waba_id": WABA_ID, "phone_number_id": number}
    return run(*who, coexistence.connect, code=f"sim-code-{org}{number}", **body)[0]


def refused(crm: SimpleNamespace, mode: str, org: str, number: str) -> tuple[str, bool]:
    with pytest.raises(accounts.BadNumber) as caught:
        connect_as(crm, mode, org, number)
    error = caught.value  # sin el `IntegrityError` a la vista
    hidden = error.__suppress_context__ or error.__context__ is None
    return str(error), error.__cause__ is None and hidden


@pytest.mark.parametrize(
    ("first", "then"),
    [("CLOUD_API", "COEXISTENCE"), ("COEXISTENCE", "CLOUD_API"), ("CLOUD_API", "CLOUD_API")],
)
def test_a_waba_of_another_organization_is_refused_in_any_mode_like_a_malformed_number(
    crm: SimpleNamespace, both: FakeGraph, migrator: DB, first: str, then: str
) -> None:
    connect_as(crm, first, "a", PHONE_NUMBER_ID)
    before = migrator.execute(COUNTS).fetchone()
    malformed = refused(crm, "CLOUD_API", "b", "no-es-un-numero")
    assert refused(crm, then, "b", SECOND) == malformed == (accounts.NUMBER_REFUSED, True)
    assert migrator.execute(COUNTS).fetchone() == before
    connect_as(crm, then, "a", SECOND)  # en la misma organización, los dos modos conviven
    row = "SELECT array_agg(DISTINCT organization_id), count(*) FROM channel_accounts"
    assert migrator.execute(row).fetchone() == ([crm.a], 2)


def test_raw_sql_as_the_app_role_replays_the_previous_image_and_cannot_share_a_waba(
    crm: SimpleNamespace, both: FakeGraph, migrator: DB
) -> None:
    """Como crm_app y con la RLS de B, la fila de A no se ve y aun así protege, en los dos modos.
    Las escrituras de la imagen anterior (`OLD_WRITE`, `COEXIST`) siguen valiendo en su org."""
    connect_as(crm, "COEXISTENCE", "a", PHONE_NUMBER_ID)
    with app() as raw:
        raw.autocommit = True
        set_org = "SELECT set_config('app.tenant_id', %s, false)"
        raw.execute(set_org, [str(crm.b)])
        for sql, extra in ((OLD_WRITE, []), (COEXIST, ["COEXISTENCE", AT])):
            with pytest.raises(psycopg.errors.ExclusionViolation) as caught:
                raw.execute(sql, [uuid4(), crm.b, "WHATSAPP", SECOND, WABA_ID, *extra])
            assert caught.value.diag.constraint_name == WABA_OWNER
        raw.execute(OLD_WRITE, [uuid4(), crm.b, "WHATSAPP", SECOND, OTHER_WABA])  # otro WABA
        raw.execute(OLD_WRITE, [uuid4(), crm.b, "INSTAGRAM", SECOND, WABA_ID])  # solo WhatsApp
        for org in (crm.a, crm.b):  # sin WABA (NULL) nunca choca
            raw.execute(set_org, [str(org)])
            raw.execute(OLD_WRITE, [uuid4(), org, "SANDBOX", f"sandbox-{org}", None])
        raw.execute(set_org, [str(crm.a)])  # la misma organización: los dos modos conviven
        raw.execute(OLD_WRITE, [uuid4(), crm.a, "WHATSAPP", "100000000000444", WABA_ID])
        raw.execute(COEXIST, [uuid4(), crm.a, "WHATSAPP", "100000000000445", WABA_ID,
                              "COEXISTENCE", AT])  # fmt: skip
    migrator.execute("UPDATE channel_accounts SET deleted_at = now() WHERE organization_id = %s",
                     [crm.a])  # fmt: skip
    with app() as raw:  # A ya no tiene cuentas vivas de ese WABA: B puede
        raw.execute("SELECT set_config('app.tenant_id', %s, true)", [str(crm.b)])
        raw.execute(OLD_WRITE, [uuid4(), crm.b, "WHATSAPP", "100000000000446", WABA_ID])
        raw.rollback()


@pytest.mark.parametrize("modes", [("CLOUD_API", "COEXISTENCE"), ("COEXISTENCE", "CLOUD_API")])
def test_two_organizations_on_one_waba_in_two_modes_wait_for_each_other(
    crm: SimpleNamespace, both: FakeGraph, migrator: DB, monkeypatch: pytest.MonkeyPatch,
    modes: tuple[str, str],
) -> None:  # fmt: skip
    """El mismo cerrojo en las dos altas: nunca están las dos a la vez dentro de la transacción
    (sin él, un deadlock en la `EXCLUDE`); la segunda recibe el `BadNumber` de siempre."""
    barrier, ask, outcome = threading.Barrier(2, timeout=10), graph.phone_number, list[Any]()

    def together(*args: Any) -> Any:
        found = ask(*args)
        barrier.wait()  # las dos, a la vez, hasta la transacción
        return found

    monkeypatch.setattr(graph, "phone_number", together)
    seen = inside_alone(monkeypatch)

    def submit(mode: str, org: str) -> None:
        try:
            outcome.append(connect_as(crm, mode, org, PHONE_NUMBER_ID if org == "a" else SECOND))
        except Exception as error:  # noqa: BLE001 — se comprueba abajo
            outcome.append(error)
        finally:
            connections.close_all()

    pair = [threading.Thread(target=submit, args=(m, o)) for m, o in zip(modes, "ab", strict=True)]
    for thread in pair:
        thread.start()
    for thread in pair:
        thread.join(20)
    lost = [o for o in outcome if isinstance(o, Exception)]
    assert len(outcome) == 2 and len(lost) == 1 and isinstance(lost[0], accounts.BadNumber), outcome
    assert str(lost[0]) == accounts.NUMBER_REFUSED and seen == [0, 0]
    assert migrator.execute(COUNTS).fetchone() == (1, 1)


def test_a_coexistence_account_refuses_a_pasted_token_and_others_do_not_exist(
    crm: SimpleNamespace, both: FakeGraph, migrator: DB
) -> None:
    mine = connect_as(crm, "COEXISTENCE", "a", PHONE_NUMBER_ID)
    both.calls.clear()
    before, token = everything(migrator), {"access_token": NEW_TOKEN}
    for who in (crm.sam, crm.bea):  # sin `channels.manage`: el permiso antes que el modo
        with pytest.raises(AccessDenied):
            run(crm.a, who, accounts.rotate_token, channel_account_id=mine.pk, **token)
        assert reply(send(signed(who), "post", f"{BASE}{mine.pk}/token/", token)) == DENIED
    with pytest.raises(accounts.PastedTokenRefused):  # suya: un estado, no un 404
        run(crm.a, crm.ana, accounts.rotate_token, channel_account_id=mine.pk,
            access_token=NEW_TOKEN)  # fmt: skip
    for target in (mine.pk, uuid4()):  # de otra organización o de ninguna: el mismo 404
        with pytest.raises(ObjectDoesNotExist):
            run(crm.b, crm.luis, accounts.rotate_token, channel_account_id=target,
                access_token=NEW_TOKEN)  # fmt: skip
    answer = send(signed(crm.ana), "post", f"{BASE}{mine.pk}/token/", token)
    assert (answer.status_code, answer.json()["code"]) == (409, "CHANNEL_COEXISTENCE_TOKEN")
    luis, theirs = signed(crm.luis), BASE.replace("org-a", "org-b")
    for target in (mine.pk, uuid4()):
        assert reply(send(luis, "post", f"{theirs}{target}/token/", token)) == NOT_FOUND
    assert both.calls == [] and everything(migrator) == before  # ni Meta ni la base


def test_the_migration_refuses_wabas_already_shared_and_says_only_how_many(
    crm: SimpleNamespace, both: FakeGraph, migrator: DB
) -> None:
    step = importlib.import_module("apps.conversations.migrations.0083_channel_accounts_waba_owner")
    connect_as(crm, "CLOUD_API", "a", PHONE_NUMBER_ID)
    with app() as raw, pytest.raises(RuntimeError, match="BYPASSRLS"):
        step.refuse_shared_wabas(raw.cursor())  # crm_app no ve las demás organizaciones
    with migrator.transaction(force_rollback=True), migrator.cursor() as cursor:
        cursor.execute(COEXIST, [uuid4(), crm.a, "WHATSAPP", SECOND, WABA_ID, "COEXISTENCE", AT])
        step.refuse_shared_wabas(cursor)  # un WABA en una sola organización: pasa
        held = "SELECT mode FROM pg_locks WHERE pid = pg_backend_pid() AND relation = %s::regclass"
        assert ("AccessExclusiveLock",) in cursor.execute(held, ["channel_accounts"]).fetchall()
        cursor.execute(f"ALTER TABLE channel_accounts DROP CONSTRAINT {WABA_OWNER}")
        theirs = uuid4()
        cursor.execute(OLD_WRITE, [theirs, crm.b, "WHATSAPP", "100000000000446", WABA_ID])
        gone = "UPDATE channel_accounts SET deleted_at = {} WHERE id = %s"
        cursor.execute(gone.format("now()"), [theirs])
        step.refuse_shared_wabas(cursor)  # una desconectada no cuenta
        cursor.execute(OLD_WRITE, [uuid4(), crm.b, "INSTAGRAM", "100000000000447", WABA_ID])
        step.refuse_shared_wabas(cursor)  # ni otra plataforma con el mismo padre (#1360)
        cursor.execute(gone.format("NULL"), [theirs])
        parent = "SELECT * FROM resolve_channel_accounts_by_parent('WHATSAPP', %s)"
        found = cursor.execute(parent, [WABA_ID]).fetchall()  # las dos, en una llamada (#1360)
        assert len(found) == 3 and {row[0] for row in found} == {crm.a, crm.b}
        with pytest.raises(RuntimeError) as caught:
            step.refuse_shared_wabas(cursor)
    message = str(caught.value)
    assert "1 WABA(s) connected in more than one organization" in message
    for secret in (WABA_ID, PHONE_NUMBER_ID, str(crm.a), str(crm.b), str(theirs)):
        assert secret not in message


def test_going_back_over_0083_gives_up_behind_a_writer_instead_of_waiting_forever(
    migrator: DB,
) -> None:
    """#1360 (revisión de #1363): hacia atrás, la `0083` toma su bloqueo con `lock_timeout`."""
    with psycopg.connect(migrator_conninfo()) as holder, as_migrator():
        holder.execute("LOCK TABLE channel_accounts IN ROW EXCLUSIVE MODE")
        started = time.monotonic()
        with pytest.raises(OperationalError) as caught:
            call_command("migrate", "conversations", "0082", verbosity=0)
        waited = time.monotonic() - started
        holder.rollback()
        call_command("migrate", verbosity=0)
    assert caught.value.__cause__.sqlstate == "55P03" and waited < 30  # type: ignore[union-attr]
