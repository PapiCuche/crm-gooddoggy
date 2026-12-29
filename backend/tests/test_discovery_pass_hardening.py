"""F7-13d28 (#1452; ADR-002 §3.3, ADR-029 §6 y §12): la pasada del descubrimiento da la vuelta una
vez, cada lectura filtra también por la organización del scope y un fallo de la base en una
organización (un error, un tiempo agotado, la conexión cortada) no deja sin turno a las demás. Las
horas son fijas (ningún reloj real); PostgreSQL real con `crm_app`; sin Meta."""

import datetime as dt
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.db import connection

from apps.conversations import discovery, tasks
from core.tenancy.context import current
from tests.test_channel_health import THEIRS, account
from tests.test_conversation_commands import world, writer
from tests.test_conversations_dispatch import queue
from tests.test_discovery_without_caller_time import queue_in_b

__all__ = ["world", "writer"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
T = dt.datetime(2026, 1, 1, 12, tzinfo=dt.UTC)  # la hora fija de las pruebas
HOUR = dt.timedelta(hours=1)
TENANT = "current_setting('app.tenant_id')"
QUEUED_DUE = discovery.QUEUED_DUE  # el de verdad, antes de cualquier `monkeypatch`


@pytest.fixture(autouse=True)
def fresh_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discovery, "_NEXT", {})


class Log:
    """Lo que el descubrimiento registra, con sus campos exactos."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def warning(self, event: str, **fields: Any) -> None:
        self.calls.append(("warning", event, fields))

    def error(self, event: str, **fields: Any) -> None:
        self.calls.append(("error", event, fields))


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> Log:
    recorder = Log()
    monkeypatch.setattr(discovery, "logger", recorder)
    return recorder


# --- La vuelta: filas en orden de id, sin base -------------------------------------------------


def ids(*ns: int) -> list[tuple[UUID, UUID]]:
    return [(UUID(int=1000), UUID(int=n)) for n in ns]


def fake(total: int, calls: list[UUID | None]) -> Callable[[str, UUID | None], list[Any]]:
    """`function(p_after, PAGE)` sobre las filas 1..total, como las `*_open`."""

    def page(function: str, after: UUID | None) -> list[Any]:
        calls.append(after)
        rows = ids(*range(1, total + 1))
        return [r for r in rows if after is None or r[-1] > after][: discovery.PAGE]

    return page


@pytest.mark.parametrize(
    ("total", "page", "pages", "start", "wanted", "cursor"),
    [
        (7, 2, 3, None, [1, 2, 3, 4, 5, 6], 6),  # para en su tope; la siguiente sigue tras la 6
        (7, 2, 3, 6, [7, 1, 2, 3, 4], 4),  # llega al final: da la vuelta (antes: solo la 7)
        (5, 2, 10, 3, [4, 5, 1, 2, 3], 3),  # la vuelta entera, hasta donde empezó incluida
        (4, 2, 10, 2, [3, 4, 1, 2], 2),  # una página llena que acaba justo donde empezó
        (5, 2, 10, 1, [2, 3, 4, 5, 1], 1),  # la página de la vuelta pasa de donde empezó
        (3, 2, 10, None, [1, 2, 3], None),  # desde el principio: ve todas una vez, sin vuelta
        (3, 2, 10, 99, [1, 2, 3], None),  # donde quedó ya no existe: da la vuelta y acaba
        (3, 1, 3, 3, [1, 2], 2),  # la vuelta también cuenta en el tope de páginas
        (2, 1, 1, 2, [], None),  # la página vacía del final gasta la pasada: la siguiente, desde 0
    ],
)
def test_a_resumed_pass_wraps_once_and_never_repeats_a_row(
    monkeypatch: pytest.MonkeyPatch, total: int, page: int, pages: int, start: int | None,
    wanted: list[int], cursor: int | None,
) -> None:  # fmt: skip
    calls: list[UUID | None] = []
    monkeypatch.setattr(discovery, "_page", fake(total, calls))
    monkeypatch.setattr(discovery, "PAGE", page)
    monkeypatch.setattr(discovery, "PAGES", pages)
    discovery._NEXT["f"] = None if start is None else UUID(int=start)
    assert discovery.candidates("f") == ids(*wanted)
    assert discovery._NEXT["f"] == (None if cursor is None else UUID(int=cursor))
    assert len(calls) <= pages


def test_passes_after_passes_cover_the_whole_list_once_before_repeating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """10.001 filas con páginas de 500 y 20 por pasada, en pequeño: 9 filas, páginas de 2 y 3
    por pasada. Juntas, las pasadas recorren la lista en círculo, sin saltar ni repetir."""
    calls: list[UUID | None] = []
    monkeypatch.setattr(discovery, "_page", fake(9, calls))
    monkeypatch.setattr(discovery, "PAGE", 2)
    monkeypatch.setattr(discovery, "PAGES", 3)
    seen: list[int] = []
    for _ in range(6):
        rows = [r[-1].int for r in discovery.candidates("f")]
        assert len(rows) == len(set(rows)) and len(rows) >= 5  # nunca una pasada casi vacía
        seen += rows
    circle = [n % 9 + 1 for n in range(len(seen))]
    assert seen == circle


def test_the_wrap_follows_the_uuid_order_of_postgresql(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Con ids reales: la vuelta corta donde empezó según el orden de `uuid` de la base."""
    made = [account(world.a), account(world.a, "100000000000022"),
            account(world.a, "100000000000027"),
            account(world.b, "100000000000021", external_parent_id=THEIRS)]  # fmt: skip
    every = discovery.candidates("channel_accounts_health_open")
    assert sorted(pk for _, pk in every) == sorted(made) and discovery._NEXT == {
        "channel_accounts_health_open": None
    }
    monkeypatch.setattr(discovery, "PAGE", 2)
    monkeypatch.setattr(discovery, "PAGES", 3)
    for at in range(4):
        discovery._NEXT["channel_accounts_health_open"] = every[at][1]
        rows = discovery.candidates("channel_accounts_health_open")
        assert rows == every[at + 1 :] + every[: at + 1], at


# --- El filtro por organización: aunque la conexión no tuviera RLS ------------------------------


def test_each_message_read_filters_by_the_organization_of_its_scope(
    world: SimpleNamespace, migrator: DB
) -> None:
    """`crm_migrator` salta RLS: solo el filtro de la consulta deja fuera a la otra organización
    (la de B, más antigua, ganaría el `min`)."""
    mine, theirs = queue(world), queue_in_b(world)
    for message, at in ((mine, T), (theirs, T - HOUR)):
        migrator.execute("UPDATE messages SET created_at = %s WHERE id = %s", [at, message.pk])
    after = T + HOUR
    for org, wanted in ((world.a, T), (world.b, T - HOUR)):
        assert migrator.execute(discovery.QUEUED_DUE, [org, after]).fetchall() == [(wanted,)]
    sent = [mine.pk, theirs.pk]
    migrator.execute("UPDATE messages SET delivery_status = 'SENDING' WHERE id = ANY(%s)", [sent])
    for message, at in ((mine, T), (theirs, T - HOUR)):
        migrator.execute("UPDATE messages SET sending_at = %s WHERE id = %s", [at, message.pk])
    for org, wanted in ((world.a, T), (world.b, T - HOUR)):
        assert migrator.execute(discovery.SENDING_DUE, [org, after]).fetchall() == [(wanted,)]
    assert tasks.sending_organizations(after, 10) == [world.b, world.a]  # y como antes, con RLS


# --- Un fallo en una organización: las demás siguen ---------------------------------------------


def fails_in(org: UUID) -> str:
    return f"{TENANT} = '{org}'"


def failing(kind: str, org: UUID) -> str:
    """`QUEUED_DUE` con un fallo real de PostgreSQL solo en el scope de `org`."""
    when = fails_in(org)
    extra = {
        "error": f"1 / (CASE WHEN {when} THEN 0 ELSE 1 END) = 1",  # 22012, sin plegar al planear
        "timeout": f"(SELECT count(*) FROM pg_sleep(CASE WHEN {when} THEN 1 ELSE 0 END)) = 1",  # noqa: S608
        "cut": f"(CASE WHEN {when} THEN pg_terminate_backend(pg_backend_pid()) ELSE true END)",
    }[kind]
    return f"{QUEUED_DUE} AND {extra}"


@contextmanager
def tiny_timeout(org: UUID) -> Iterator[None]:
    """`statement_timeout` de 50 ms solo en la transacción del scope de `org` (como `SET LOCAL`)."""

    def wrapper(execute: Any, sql: str, params: Any, many: bool, context: dict[str, Any]) -> Any:
        if "pg_sleep" in sql and (ctx := current()) is not None and ctx.organization_id == org:
            context["cursor"].cursor.execute("SELECT set_config('statement_timeout', '50ms', true)")
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper):
        yield


def due_in_both(world: SimpleNamespace, migrator: DB) -> None:
    for message, at in ((queue(world), T), (queue_in_b(world), T - HOUR)):
        migrator.execute("UPDATE messages SET created_at = %s WHERE id = %s", [at, message.pk])


@pytest.mark.parametrize(("kind", "code"), [("error", "22012"), ("timeout", "57014"),
                                            ("cut", "57P01")])  # fmt: skip
@pytest.mark.parametrize("broken", ["a", "b"])
def test_a_database_failure_in_one_organization_leaves_the_others_their_turn(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch, log: Log,
    kind: str, code: str, broken: str,
) -> None:  # fmt: skip
    """Antes o después de la buena en el orden de id; con la conexión cortada, la siguiente
    organización abre otra. Se registra el id de la que falló y el tipo y el código del error,
    nada de la otra ni del texto del error; una sola alerta por pasada."""
    due_in_both(world, migrator)
    bad, good = (world.a, world.b) if broken == "a" else (world.b, world.a)
    monkeypatch.setattr(discovery, "QUEUED_DUE", failing(kind, bad))
    with tiny_timeout(bad):
        assert tasks.queued_organizations(T + HOUR, 10) == [good]
    assert log.calls == [
        ("warning", "discovery.organization_failed",
         {"function": "messages_queued_open", "organization_id": str(bad),
          "error": "OperationalError" if kind != "error" else "DataError", "sqlstate": code}),
        ("error", "discovery.pass_incomplete",
         {"function": "messages_queued_open", "failed": 1,
          "errors": ["OperationalError" if kind != "error" else "DataError"]}),
    ]  # fmt: skip
    assert str(good) not in repr(log.calls)
    monkeypatch.setattr(discovery, "QUEUED_DUE", failing("error", UUID(int=0)))  # nadie falla
    assert tasks.queued_organizations(T + HOUR, 10) == [world.b, world.a]  # la conexión, sana


def test_every_organization_failing_raises_one_alert_and_returns_nothing(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch, log: Log
) -> None:
    due_in_both(world, migrator)
    monkeypatch.setattr(discovery, "QUEUED_DUE", f"{discovery.QUEUED_DUE} AND 1 / 0 = 1")
    assert tasks.queued_organizations(T + HOUR, 10) == []
    assert [level for level, _, _ in log.calls] == ["warning", "warning", "error"]
    assert log.calls[-1][2] == {"function": "messages_queued_open", "failed": 2,
                                "errors": ["DataError"]}  # fmt: skip


def test_an_organization_that_always_fails_never_moves_the_turns_of_the_others(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch, log: Log
) -> None:
    """Una por pasada: la rotación y el cursor son los mismos que sin el fallo, así que la sana
    tiene su turno en cada vuelta; y con toda la lista en una pasada, en todas."""
    due_in_both(world, migrator)
    first, second = sorted((world.a, world.b))
    monkeypatch.setattr(discovery, "PAGE", 1)
    monkeypatch.setattr(discovery, "PAGES", 1)
    healthy: list[Any] = []
    for _ in range(5):
        tasks.queued_organizations(T + HOUR, 10)
        healthy.append(discovery._NEXT["messages_queued_open"])
    discovery._NEXT.clear()
    monkeypatch.setattr(discovery, "QUEUED_DUE", failing("error", first))
    got, cursors = [], []
    for _ in range(5):
        got.append(tasks.queued_organizations(T + HOUR, 10))
        cursors.append(discovery._NEXT["messages_queued_open"])
    assert cursors == healthy and got == [[], [second], [], [], [second]]
    monkeypatch.setattr(discovery, "PAGES", 3)
    assert [tasks.queued_organizations(T + HOUR, 10) for _ in range(3)] == [[second]] * 3


def test_a_health_read_that_fails_in_one_organization_keeps_the_other_accounts(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, log: Log
) -> None:
    mine = account(world.a)
    theirs = account(world.b, "100000000000021", external_parent_id=THEIRS)
    later = T.replace(year=2100)  # las dos, con la comprobación vieja: vencidas
    assert sorted(tasks.health_due(later, 10)) == sorted([(world.a, mine), (world.b, theirs)])
    breaking = (
        f"{discovery.HEALTH_DUE} AND 1 / (CASE WHEN {fails_in(world.b)} THEN 0 ELSE 1 END) = 1"
    )
    monkeypatch.setattr(discovery, "HEALTH_DUE", breaking)
    assert tasks.health_due(later, 10) == [(world.a, mine)]
    assert [(level, fields.get("organization_id")) for level, _, fields in log.calls] == [
        ("warning", str(world.b)), ("error", None)
    ]  # fmt: skip


def test_a_failure_that_is_not_from_the_database_still_stops_the_pass(
    world: SimpleNamespace, migrator: DB, log: Log
) -> None:
    """Un fallo del código (no de la base) no se esconde como «una organización que falló»."""
    due_in_both(world, migrator)

    def wrapper(execute: Any, sql: str, params: Any, many: bool, context: dict[str, Any]) -> Any:
        if sql == discovery.QUEUED_DUE:
            raise RuntimeError("del código")
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper), pytest.raises(RuntimeError):
        tasks.queued_organizations(T + HOUR, 10)
    assert log.calls == []
