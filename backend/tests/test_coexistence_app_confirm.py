"""F7-13d8 (#1372; ADR-032 §3, §7, §10): la confirmación de una desconexión desde el teléfono solo
desconecta con un «no» claro de Meta (o el token que ya no vale, como dice §3), y la libreta no
cuenta un ítem de una cuenta que se cierra o se borra a la vez. PostgreSQL real con `crm_app`; la
Graph API, del simulador; nada llama a Meta."""

import threading
import time
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.core import mail as django_mail
from django.db import connection

from apps.conversations import contacts_sync, tasks
from apps.conversations import graph as graph_api
from core.tenancy.scope import tenant_scope
from tests.conftest import migrator_conninfo
from tests.meta_sim import coexistence as sim
from tests.meta_sim.graph import TEST_TOKEN, FakeGraph
from tests.meta_sim.webhooks import PHONE_NUMBER_ID, WABA_ID
from tests.test_coexistence_contacts_sync import ask as ask_book
from tests.test_coexistence_contacts_sync import audits, book, send
from tests.test_coexistence_echoes import talk, webhook
from tests.test_coexistence_webhook import OTHER_NUMBER, coex, events, receive, state, world
from tests.test_contacts_api import crm, real_stack
from tests.test_meta_webhook import channel
from tests.test_whatsapp_outbound import graph

__all__ = ["channel", "crm", "graph", "real_stack", "talk", "world"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
WAITING = (
    "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a USING (pid)"
    " WHERE NOT l.granted AND a.usename = 'crm_app'"
)


def disconnected(world: SimpleNamespace) -> UUID:
    """Una cuenta en coexistencia que un `account_update` de baja dejó sin confirmar."""
    mine = coex(world.a)
    assert receive("partner_removed") == {"PROCESSED": 1}
    assert state(world.a, mine) == ("DEGRADED", "APP_DISCONNECTED")
    return mine


def refuse(error: type[Exception]) -> Any:
    def refused(*_: Any, **__: Any) -> None:
        raise error

    return refused


# --- La confirmación: solo un «no» claro o el token que ya no vale (ADR-032 §3) ---------------


def test_an_explicit_no_from_meta_confirms_disconnects_and_tells_the_managers(
    world: SimpleNamespace, migrator: DB
) -> None:
    mine = disconnected(world)
    world.graph.on_biz_app.clear()  # `is_on_biz_app: false`
    assert tasks.check_account(world.a, mine) == "APP_GONE"
    assert state(world.a, mine) == ("DISCONNECTED", "APP_DISCONNECTED")
    assert [m.to for m in django_mail.outbox] == [["vera@example.com"]]
    assert all(m == "GET" for m, _ in world.graph.requests)  # nunca el desregistro


@pytest.mark.parametrize("where", ["number", "app"])
def test_a_rejected_token_confirms_as_the_accepted_text_says(
    where: str, world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§3: «o el token ya no vale». Que un `190` deje `ERROR` es una decisión abierta (#1372)."""
    mine = disconnected(world)
    if where == "number":
        world.graph.token = "otro-token-que-no-es-el-de-la-cuenta"  # noqa: S105 — `401`/`190`
    else:
        monkeypatch.setattr(graph_api, "business_app", refuse(graph_api.TokenRejected))
    assert tasks.check_account(world.a, mine) == "APP_GONE"
    assert state(world.a, mine) == ("DISCONNECTED", "APP_DISCONNECTED")
    assert len(django_mail.outbox) == 1


@pytest.mark.parametrize("where", ["number", "app"])
def test_any_other_refusal_confirms_nothing_and_keeps_the_account(
    where: str, world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = disconnected(world)
    world.graph.on_biz_app.clear()  # aunque la app dijera que no: la primera lectura falla
    if where == "number":  # el número ya no está en el WABA: un `400` que no es del token
        world.graph.numbers = {OTHER_NUMBER: WABA_ID}
    else:  # p. ej., un campo que esta versión de Graph ya no tiene (`100`)
        monkeypatch.setattr(graph_api, "business_app", refuse(graph_api.GraphRejected))
    for _ in range(2):  # ni la confirmación ni la comprobación siguiente
        assert tasks.check_account(world.a, mine) == "APP_UNKNOWN"
    assert state(world.a, mine) == ("DEGRADED", "APP_DISCONNECTED")
    assert django_mail.outbox == [] and events(migrator) == ["channel_account.app_disconnected"]


@pytest.mark.parametrize("body", [{}, {"platform_type": "CLOUD_API"},
                                  {"is_on_biz_app": None, "platform_type": "CLOUD_API"},
                                  {"is_on_biz_app": "false", "platform_type": "CLOUD_API"},
                                  {"is_on_biz_app": True, "platform_type": "SMB"}])  # fmt: skip
def test_a_missing_field_is_unknown_and_never_out_of_the_app(
    body: dict[str, Any], world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N6 de la revisión de #1365: al confirmar, un campo que falta no es «fuera de la app»."""
    mine = disconnected(world)
    monkeypatch.setattr(graph_api, "_ask", lambda *_, **__: body)  # solo la lectura de la app
    retried: list[int] = []

    def retry(**kw: Any) -> Exception:
        retried.append(kw["countdown"])
        return RuntimeError("otra vez")

    monkeypatch.setattr(tasks.confirm_app, "retry", retry)
    with pytest.raises(RuntimeError):  # Meta no lo sabe: se reintenta, acotado
        tasks.confirm_app.run(str(mine), str(world.a))
    assert retried == [tasks.BACKOFF_SECONDS]
    assert state(world.a, mine) == ("DEGRADED", "APP_DISCONNECTED") and django_mail.outbox == []


def test_a_refusal_no_longer_reconnects_or_disconnects_a_confirmed_account(
    world: SimpleNamespace, migrator: DB
) -> None:
    gone = coex(world.a, status="DISCONNECTED", status_detail="APP_DISCONNECTED")
    world.graph.numbers = {OTHER_NUMBER: WABA_ID}
    assert tasks.check_account(world.a, gone) == "APP_UNKNOWN"
    assert state(world.a, gone) == ("DISCONNECTED", "APP_DISCONNECTED") and events(migrator) == []


def test_the_number_read_tells_a_rejected_token_from_another_refusal(graph: FakeGraph) -> None:
    with pytest.raises(graph_api.TokenRejected):
        graph_api.phone_number("otro-token", WABA_ID, PHONE_NUMBER_ID)
    graph.numbers = {OTHER_NUMBER: WABA_ID}
    with pytest.raises(graph_api.GraphRejected) as refused:
        graph_api.phone_number(TEST_TOKEN, WABA_ID, PHONE_NUMBER_ID)
    assert type(refused.value) is graph_api.GraphRejected
    graph.numbers = {PHONE_NUMBER_ID: "100000000000097"}  # otro WABA: `400`/`100`
    with pytest.raises(graph_api.GraphRejected) as refused:
        graph_api.phone_number(TEST_TOKEN, WABA_ID, PHONE_NUMBER_ID)
    assert type(refused.value) is graph_api.GraphRejected


# --- La libreta: un cierre o un borrado a la vez no deja contar el ítem ------------------------


def held(sql: str, pk: UUID) -> psycopg.Connection[Any]:
    """Otra conexión que cambia la cuenta y no confirma todavía (la pasada de los plazos o el
    borrado al desconectar)."""
    other = psycopg.connect(migrator_conninfo())
    other.execute(sql, [pk])
    return other


@pytest.mark.parametrize("sql", [
    "UPDATE channel_accounts SET contacts_sync_state = 'EXPIRED' WHERE id = %s",
    "UPDATE channel_accounts SET deleted_at = now() WHERE id = %s",
])  # fmt: skip
@pytest.mark.parametrize("before", ["REQUESTED", "IN_PROGRESS"])
def test_an_item_waits_for_a_close_or_delete_at_the_same_time_and_is_not_counted(
    sql: str, before: str, talk: SimpleNamespace, migrator: DB
) -> None:
    ask_book(migrator, before)
    found: list[tuple[str, str | None]] = []

    def work() -> None:
        try:
            with connection.cursor() as cursor:  # no esperar sin fin si el bloqueo falta
                cursor.execute("SET lock_timeout = '20s'")
            with tenant_scope(webhook(talk.crm.a)) as scope:
                found.append(contacts_sync.receive(scope, talk.account, sim.contact(), 1))
        finally:
            connection.close()

    closing = held(sql, talk.account)
    worker = threading.Thread(target=work)
    try:
        worker.start()
        deadline = time.monotonic() + 15
        while migrator.execute(WAITING).fetchone() != (1,):  # el ítem espera a la cuenta
            assert time.monotonic() < deadline and worker.is_alive() and not found
            time.sleep(0.05)
        closing.commit()
    finally:
        closing.close()
        worker.join(timeout=30)
    assert found == [("IGNORED", "NOT_AUTHORIZED")]
    assert audits(migrator) == []  # tampoco empezó la libreta


def test_a_close_waits_for_an_item_that_already_holds_the_account(
    talk: SimpleNamespace, migrator: DB
) -> None:
    """Al revés: el ítem que leyó primero cuenta y el cierre espera a que termine."""
    ask_book(migrator, "IN_PROGRESS")
    done = threading.Event()

    def close() -> None:
        with psycopg.connect(migrator_conninfo(), autocommit=True) as other:
            other.execute(
                "UPDATE channel_accounts SET contacts_sync_state = 'EXPIRED' WHERE id = %s",
                [talk.account],
            )  # fmt: skip
        done.set()

    with tenant_scope(webhook(talk.crm.a)) as scope:
        assert contacts_sync.receive(scope, talk.account, sim.contact(), 1) == ("PROCESSED", None)
        closer = threading.Thread(target=close)
        closer.start()
        assert not done.wait(1.0)  # bloqueada por el `FOR SHARE` del ítem
    closer.join(timeout=30)
    assert done.is_set()


@pytest.mark.parametrize("phone", [51900000001, 5.1e10, True, ["51900000001"],
                                   {"number": "51900000001"}])  # fmt: skip
def test_a_phone_that_is_not_text_is_a_bad_phone(
    phone: Any, talk: SimpleNamespace, migrator: DB
) -> None:
    ask_book(migrator)
    row = sim.contact() | {"contact": {"user_id": "1", "phone_number": phone}}
    with tenant_scope(webhook(talk.crm.a)) as scope:
        assert contacts_sync.receive(scope, talk.account, row, 1) == ("IGNORED", "BAD_PHONE")
        broken = sim.contact() | {"contact": "51900000001"}  # sin objeto: sin teléfono
        assert contacts_sync.receive(scope, talk.account, broken, 1) == ("IGNORED", "NO_PHONE")


def test_the_book_still_counts_a_related_number_through_the_webhook(
    talk: SimpleNamespace, migrator: DB
) -> None:
    ask_book(migrator)
    assert send(sim.contact()) == {"PROCESSED": 1}
    assert {r["ignored_reason"] for r in book(migrator)} == {None}
    assert len(audits(migrator)) == 1
