"""F7-13d25 (#1440; ADR-002 §3.3, ADR-029 §6 y §12, ADR-033 §7): ninguna función `SECURITY DEFINER`
que `crm_app` puede llamar filtra ni ordena las filas de otras organizaciones por una hora que elige
quien llama. Las nuevas (`*_open`) solo dicen quién tiene algo abierto; la fecha y el orden se miran
en el scope de cada organización (`discovery`), con el mismo resultado de antes. PostgreSQL real
con `crm_app`; sin Meta."""

import datetime as dt
import re
import threading
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.core.management import call_command
from django.db import connection, connections
from django.utils import timezone

from apps.conversations import discovery, tasks
from apps.conversations.models import ChannelAccount
from core.tenancy.context import TenantContextError
from core.tenancy.scope import tenant_scope
from tests import test_conversations_tables as tables
from tests.test_channel_health import THEIRS, account
from tests.test_coexistence_webhook import coex
from tests.test_conversation_commands import audit, world, writer
from tests.test_conversations_dispatch import Counting, Retrying, backdate, queue
from tests.test_memberships import ctx
from tests.test_message_sweeper import hold
from tests.test_pipelines_tables import as_migrator

__all__ = ["world", "writer"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
_0103 = import_module("apps.conversations.migrations.0103_discovery_without_caller_time")
HOUR, MINUTE = dt.timedelta(hours=1), dt.timedelta(minutes=1)
OLD = {  # la firma anterior, con lo que hace ahora con la hora que se le pasa
    "public.channel_accounts_health_due(timestamptz, integer)": "SELECT * FROM {}(%s, 50)",
    "public.messages_queued_organizations(timestamptz, integer)": "SELECT {}(%s, 50)",
    "public.messages_sending_organizations(timestamptz, integer)": "SELECT {}(%s, 50)",
    "public.channel_accounts_sync_due(interval, interval, integer)": "SELECT * FROM {}(%s, %s, 50)",
}
# F7-13d26 (#1447): las firmas anteriores de la imagen anterior, que solo pasan a la nueva (sus
# pruebas, en `test_ingest_aligned_windows`): una ventana alineada y cerrada, o 90 días fijos.
DELEGATED = {
    "public.meta_ingest_counts(timestamptz, timestamptz)": "meta_ingest_window_counts(v_n)",
    "public.webhook_ingress_purge(integer, integer)": "webhook_ingress_purge_expired(p_limit)",
}
# Las que reciben una hora y sí la usan, con su razón (y el work item que las revisa).
ALLOWED = {
    "public.webhook_ingress_claim(integer, integer)":
        "`p_lease_seconds` es lo que dura el reclamo (10..900 s); elige por `now()`",
    "public.webhook_ingress_claim_kinds(integer, integer, boolean)":
        "`p_lease_seconds` es lo que dura el reclamo (10..900 s); elige por `now()`",
}  # fmt: skip
TIME_TYPES = {
    "timestamp with time zone",
    "timestamp without time zone",
    "date",
    "interval",
    "time with time zone",
    "time without time zone",
    "tstzrange",
    "tsrange",
    "daterange",
}
# Los argumentos de entrada (nombre y tipo) de cada `SECURITY DEFINER` que `crm_app` puede llamar.
CATALOG = (
    "SELECT p.oid::regprocedure::text, array_agg(a.name ORDER BY a.i), "
    "array_agg(format_type(a.typ, NULL) ORDER BY a.i) "
    "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace CROSS JOIN LATERAL ("
    " SELECT coalesce(p.proargnames[u.i], '') AS name, u.t AS typ, u.i,"
    " coalesce(p.proargmodes[u.i], 'i') AS mode"
    " FROM unnest(coalesce(p.proallargtypes, p.proargtypes::oid[])) WITH ORDINALITY u(t, i)) a "
    "WHERE n.nspname = 'public' AND p.prosecdef AND a.mode IN ('i', 'b', 'v') "
    "AND has_function_privilege('crm_app', p.oid, 'EXECUTE') GROUP BY p.oid"
)
TIME_WORD = re.compile(r"day|hour|minute|mins|second|secs|age|wait|before|since|until|ago")
SHAPE = (
    "SELECT pg_get_function_identity_arguments(p.oid), pg_get_function_result(p.oid), p.prosecdef,"
    " pg_get_userbyid(p.proowner), p.provolatile, p.proconfig::text,"
    " has_function_privilege('crm_app', p.oid, 'EXECUTE'),"
    " has_function_privilege('public', p.oid, 'EXECUTE') FROM pg_proc p WHERE p.proname = %s"
)
PATH = '{"search_path=pg_catalog, public, pg_temp"}'


@pytest.fixture(autouse=True)
def fresh_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    """El cursor vive en la memoria del proceso: cada prueba empieza desde el principio."""
    monkeypatch.setattr(discovery, "_NEXT", {})


def raw(sql: str, args: list[Any]) -> list[tuple[Any, ...]]:
    with connection.cursor() as cursor:  # `crm_app` sin organización: solo la función ve
        cursor.execute(sql, args)
        return list(cursor.fetchall())


def queue_in_b(world: SimpleNamespace, n: int = 1) -> Any:
    """Un saliente en cola de B (todos en su única conversación abierta)."""
    if not hasattr(world, "convo_b"):
        world.convo_b = tables.conversation(world.b, world.contact_b, world.account_b)
    return tables.message(
        world.b, world.convo_b, direction="OUTBOUND", sender_type="USER",
        sender_user_id=world.luis.pk, delivery_status="QUEUED", client_message_id=UUID(int=100 + n),
    )  # fmt: skip


def stuck(world: SimpleNamespace, migrator: DB) -> dict[str, Any]:
    """En A y en B: cuentas a las que les toca la salud (hace 1 y 2 horas), una comprobada hace 10
    minutos, otra ahora, una borrada y otra en `ERROR`; mensajes en cola y enviándose, de A de hace
    una hora y de B a pocos minutos de su plazo (10 y 20), y uno de cada recién hecho."""
    now = timezone.now()
    made: dict[str, Any] = {
        "due_a": account(world.a),
        "due_b": account(world.b, "100000000000021", external_parent_id=THEIRS,
                         last_healthcheck_at=now - 2 * HOUR),
        "near": account(world.a, "100000000000027", last_healthcheck_at=now - 10 * MINUTE),
        "fresh": account(world.a, "100000000000022", last_healthcheck_at=now),
        "gone": account(world.a, "100000000000028", deleted_at=now),
        "broken": account(world.a, "100000000000029", status="ERROR",
                          status_detail="TOKEN_INVALID"),
        "queued": [queue(world), queue_in_b(world, 1)],
        "young": queue(world),
        "sending": [queue(world), queue_in_b(world, 2)],
        "recent": queue(world),
    }  # fmt: skip
    for message, minutes in zip(made["queued"], (60, 10), strict=True):
        backdate(migrator, message, minutes)
    for message, minutes in zip(made["sending"], (60, 20), strict=True):
        hold(migrator, message, minutes)
    hold(migrator, made["recent"], 1)
    return made


# --- El catálogo: ninguna función nueva con esa forma, y las anteriores ignoran la hora -------


def test_no_definer_function_crm_app_can_call_filters_by_a_time_the_caller_picks(
    world: SimpleNamespace, migrator: DB
) -> None:
    found = {}
    for signature, names, types in migrator.execute(CATALOG).fetchall():
        timed = [
            t in TIME_TYPES or (t in ("integer", "bigint", "numeric") and TIME_WORD.search(n))
            for n, t in zip(names, types, strict=True)
        ]
        if any(timed):
            found[signature] = types
    canon = (
        "SELECT array_agg(f::regprocedure::text ORDER BY f::regprocedure::text)"
        " FROM unnest(%s::text[]) f"
    )
    named, wanted = (
        migrator.execute(canon, [list(f)]).fetchone()
        for f in (found, {**OLD, **DELEGATED, **ALLOWED})
    )
    assert named == wanted  # una nueva con esa forma: falla aquí
    for signature, call in DELEGATED.items():  # pasan a la nueva; la purga no lee `p_days`
        body = migrator.execute(
            "SELECT prosrc FROM pg_proc WHERE oid = %s::regprocedure", [signature]
        ).fetchone()
        assert body is not None and call in body[0] and "p_days" not in body[0], signature
    lease = "greatest(10, least(coalesce(p_lease_seconds, 60), 900))"
    for name in (
        "webhook_ingress_claim",
        "webhook_ingress_claim_kinds",
    ):  # solo el plazo del reclamo
        body = migrator.execute("SELECT prosrc FROM pg_proc WHERE proname = %s", [name]).fetchone()
        assert body is not None and body[0].count("p_lease_seconds") == 1 and lease in body[0]
    made = stuck(world, migrator)
    open_sync = coex(world.a, "100000000000023", "100000000000024", contacts_sync_state="REQUESTED")
    for signature, sql in OLD.items():
        call = sql.format(signature.split("(")[0])
        times = ("-infinity", "infinity", timezone.now())
        if "interval" in signature:
            seen = [raw(call, [t, t]) for t in ("-100000 days", "100000 days", "1 day")]
        else:
            seen = [raw(call, [t]) for t in times]
        assert seen[0] == seen[1] == seen[2] != [], signature  # la hora que se pasa, ignorada
    for name in ("channel_accounts_health_due", "messages_queued_organizations",
                 "messages_sending_organizations"):  # fmt: skip
        body = migrator.execute("SELECT prosrc FROM pg_proc WHERE proname = %s", [name]).fetchone()
        assert body is not None and "p_before" not in body[0] and "ORDER BY min(" not in body[0]
    health = raw("SELECT * FROM public.channel_accounts_health_due(%s, 50)", ["-infinity"])
    assert health == sorted(health, key=lambda row: row[1])  # por id, no por fecha
    assert {pk for _, pk in health} == {made["due_a"], made["due_b"], open_sync}  # 15 minutos
    for name in ("messages_queued_organizations", "messages_sending_organizations"):  # 5 y 15
        assert raw(f"SELECT public.{name}(NULL, 50)", []) == [
            (o,) for o in sorted((world.a, world.b))
        ]


def test_the_health_open_function_returns_only_ids_of_live_checkable_accounts_by_id(
    world: SimpleNamespace, migrator: DB
) -> None:
    made = stuck(world, migrator)
    name = "channel_accounts_health_open"
    assert migrator.execute(SHAPE, [name]).fetchall() == [
        ("p_after uuid, p_limit integer", "TABLE(org uuid, account uuid)", True, "crm_migrator",
         "s", PATH, True, False)
    ]  # fmt: skip
    sql = "SELECT * FROM public.channel_accounts_health_open(%s, %s)"
    rows = raw(sql, [None, 10])
    live = [
        (world.a if k != "due_b" else world.b, made[k]) for k in ("due_a", "due_b", "near", "fresh")
    ]
    assert rows == sorted(live, key=lambda r: r[1])  # también la recién comprobada: sin fechas
    assert raw(sql, [rows[0][1], 10]) == rows[1:]  # la página siguiente: id mayor
    for limit, size in ((1, 1), (0, 0), (-5, 0), (None, 0), (10**6, len(rows))):
        assert raw(sql, [None, limit]) == rows[:size], limit
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM channel_accounts")
        assert cursor.fetchone() == (0,)  # RLS: la tabla, sin organización, no se ve
    with tenant_scope(ctx(world.a)):
        ChannelAccount.objects.bulk_create(
            ChannelAccount(organization_id=world.a, platform="MESSENGER", name="Página",
                           status="PENDING", external_account_id=str(100000000100000 + n))
            for n in range(501)
        )  # fmt: skip
    assert len(raw(sql, [None, 10**6])) == 500  # el tope, dentro de la función


def test_the_message_open_functions_return_only_the_organizations_with_that_status(
    world: SimpleNamespace, migrator: DB
) -> None:
    queue(world)
    b_only = queue_in_b(world)
    hold(migrator, b_only, 1)  # A: solo `QUEUED`; B: solo `SENDING`
    for name, wanted in (("messages_queued_open", world.a), ("messages_sending_open", world.b)):
        assert migrator.execute(SHAPE, [name]).fetchall() == [
            ("p_after uuid, p_limit integer", "SETOF uuid", True, "crm_migrator", "s", PATH,
             True, False)
        ]  # fmt: skip
        sql = f"SELECT * FROM public.{name}(%s, %s)"  # noqa: S608
        assert raw(sql, [None, 10]) == [(wanted,)]
        assert raw(sql, [wanted, 10]) == []  # la página siguiente: id mayor
        for limit in (0, -5, None):
            assert raw(sql, [None, limit]) == [], limit
    queue_in_b(world, 2)  # y B también en cola: las dos, en orden de id, sin repetir
    assert raw("SELECT * FROM public.messages_queued_open(NULL, 10)", []) == [
        (o,) for o in sorted((world.a, world.b))
    ]


# --- La aplicación: lo mismo de antes, en el scope de cada organización ------------------------


def test_the_most_overdue_go_first_across_organizations(
    world: SimpleNamespace, migrator: DB
) -> None:
    now = timezone.now()
    older_b = account(world.b, "100000000000021", external_parent_id=THEIRS,
                      last_healthcheck_at=now - 3 * HOUR)  # fmt: skip
    newer_a = account(world.a, last_healthcheck_at=now - HOUR)
    never_b = account(world.b, "100000000000025", external_parent_id=THEIRS, status="PENDING",
                      status_detail="WEBHOOK_NOT_SEEN", last_healthcheck_at=None)  # fmt: skip
    middle_a = account(world.a, "100000000000026", last_healthcheck_at=now - 2 * HOUR)
    wanted = [(world.b, never_b), (world.b, older_b), (world.a, middle_a), (world.a, newer_a)]
    assert tasks.health_due(now - 30 * dt.timedelta(minutes=1), 10) == wanted
    assert tasks.health_due(now - 30 * dt.timedelta(minutes=1), 2) == wanted[:2]
    assert tasks.health_due(now - 150 * dt.timedelta(minutes=1), 10) == wanted[:2]
    first, second = queue(world), queue_in_b(world, 3)
    backdate(migrator, first, 30)
    backdate(migrator, second, 90)
    assert tasks.queued_organizations(now, 10) == [world.b, world.a]  # el más antiguo primero
    assert tasks.queued_organizations(now - 60 * dt.timedelta(minutes=1), 10) == [world.b]
    hold(migrator, first, 40)
    hold(migrator, second, 20)
    assert tasks.sending_organizations(now, 10) == [world.a, world.b]
    assert tasks.sending_organizations(now, 1) == [world.a]


def test_each_deadline_keeps_its_exact_bound(world: SimpleNamespace, migrator: DB) -> None:
    """Las mismas desigualdades de antes, al microsegundo, con la hora que se pasa (sin reloj)."""
    at, tick = timezone.now() - 4 * HOUR, dt.timedelta(microseconds=1)
    edge = account(world.a, last_healthcheck_at=at)
    assert tasks.health_due(at, 10) == [(world.a, edge)] and tasks.health_due(at - tick, 10) == []
    message = queue(world)
    migrator.execute("UPDATE messages SET created_at = %s WHERE id = %s", [at, message.pk])
    assert tasks.queued_organizations(at, 10) == []  # antes de `before`, estricto
    assert tasks.queued_organizations(at + tick, 10) == [world.a]
    migrator.execute("UPDATE messages SET delivery_status = 'SENDING' WHERE id = %s", [message.pk])
    migrator.execute("UPDATE messages SET sending_at = %s WHERE id = %s", [at, message.pk])
    assert tasks.sending_organizations(at, 10) == [world.a]  # hasta `before`, incluido
    assert tasks.sending_organizations(at - tick, 10) == []


@pytest.mark.parametrize(
    "helper", [tasks.health_due, tasks.queued_organizations, tasks.sending_organizations]
)
def test_a_helper_called_inside_a_tenant_scope_fails_loudly(
    helper: Any, world: SimpleNamespace
) -> None:
    """Nunca un resultado a medias o solo de una organización: falla, aunque no haya nada."""
    for limit in (10, 0):
        with pytest.raises(TenantContextError), tenant_scope(ctx(world.a)):
            helper(timezone.now(), limit)


def test_a_pass_that_stops_at_its_page_cap_resumes_and_starves_nobody(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Páginas de una fila y una por pasada: cada pasada ve una más y la siguiente sigue desde su
    cursor; tras el final vuelve al principio. Cada cuenta y cada organización tiene turno."""
    monkeypatch.setattr(discovery, "PAGE", 1)
    monkeypatch.setattr(discovery, "PAGES", 1)
    made = stuck(world, migrator)
    due = {made["due_a"], made["due_b"], made["near"]}
    health = raw("SELECT * FROM public.channel_accounts_health_open(NULL, 10)", [])
    before = timezone.now() - 5 * MINUTE  # también la de hace 10 minutos y los de B
    turns = [[(o, pk)] if pk in due else [] for o, pk in health]
    wanted = [*turns, [], turns[0]]  # la última página llena no es el final: una pasada vacía
    assert [tasks.health_due(before, 5) for _ in wanted] == wanted
    orgs = sorted([world.a, world.b])
    for helper in (tasks.queued_organizations, tasks.sending_organizations):
        assert [helper(before, 10) for _ in range(4)] == [[orgs[0]], [orgs[1]], [], [orgs[0]]]
    monkeypatch.setattr(discovery, "PAGES", 3)  # todo en una pasada: el orden vale entre páginas
    discovery._NEXT.clear()  # desde el principio
    older = orgs[1]  # la de id mayor, con el mensaje más antiguo: sale primero
    for message in made["queued"]:
        backdate(migrator, message, 90 if message.organization_id == older else 30)
    assert tasks.queued_organizations(before, 10) == [older, orgs[0]]


# --- La imagen anterior sobre el esquema nuevo (ADR-033 §7) -------------------------------------


_old = threading.local()


def old_or_new(monkeypatch: pytest.MonkeyPatch) -> None:
    """Las tareas de `main` llaman a la función anterior tal cual; las nuevas, a `discovery`. Cada
    hilo dice qué imagen corre (`_old.on`), así que las dos pasan a la vez por el mismo código."""
    for name, sql in (
        ("queued_organizations", "SELECT public.messages_queued_organizations(%s, %s)"),
        ("sending_organizations", "SELECT public.messages_sending_organizations(%s, %s)"),
        ("health_due", "SELECT * FROM public.channel_accounts_health_due(%s, %s)"),
    ):
        new = getattr(tasks, name)

        def pick(before: Any, limit: int, _sql: str = sql, _new: Any = new) -> Any:
            if not getattr(_old, "on", False):
                return _new(before, limit)
            rows = raw(_sql, [before, limit])  # el `main` de F7-05c, F6-04b y F7-06b
            return [r[0] for r in rows] if len(rows[0] if rows else ()) == 1 else rows

        monkeypatch.setattr(tasks, name, pick)


def both(*targets: tuple[bool, Any]) -> list[Any]:
    out: list[Any] = []
    barrier = threading.Barrier(len(targets))

    def run(old: bool, target: Any) -> None:
        _old.on = old
        try:
            barrier.wait()
            out.append(target())
        finally:
            connections.close_all()

    workers = [threading.Thread(target=run, args=pair) for pair in targets]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert len(out) == len(targets)
    return out


def test_old_and_new_sending_sweeps_at_once_fail_each_message_once_and_never_resend(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = stuck(world, migrator)
    old_or_new(monkeypatch)
    done = both((True, tasks.sweep_sending), (False, tasks.sweep_sending),
                (True, tasks.sweep_sending), (False, tasks.sweep_sending))  # fmt: skip
    assert sum(done) == 2  # cada uno, una vez (ADR-029 §6: nunca se reenvía)
    moves = [c["delivery_status"] for a, c, _ in audit(migrator) if a.endswith("delivery_changed")]
    assert moves.count(["SENDING", "FAILED"]) == 2
    with tenant_scope(ctx(world.a)), connection.cursor() as cursor:
        cursor.execute("SELECT delivery_status FROM messages WHERE id = %s", [made["recent"].pk])
        assert cursor.fetchone() == ("SENDING",)  # dentro del plazo: no se toca


def test_old_and_new_queue_sweeps_at_once_send_each_message_once(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = stuck(world, migrator)
    old_or_new(monkeypatch)
    sent: list[dict[str, str]] = []
    monkeypatch.setattr(
        tasks.dispatch_message, "apply_async", lambda kwargs, **_: sent.append(kwargs)
    )
    both((True, tasks.sweep_queued), (False, tasks.sweep_queued))
    wanted = {str(m.pk) for m in made["queued"]}
    assert {k["message_id"] for k in sent} == wanted  # ni la reciente ni otra
    migrator.execute("UPDATE messages SET not_before = NULL")  # pasada su espera
    adapter = Counting()
    for kwargs in sent:  # aunque las dos lo encolen, el reclamo `SENDING` lo envía una vez
        tasks.deliver(Retrying(0), UUID(kwargs["organization_id"]), UUID(kwargs["message_id"]),
                      adapter.resolve)  # fmt: skip
    assert adapter.calls == len(wanted)


def test_the_previous_health_pass_checks_exactly_what_is_due_once(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """Con el plazo por omisión (15 minutos, el de producción): la pasada anterior y la nueva
    comprueban las mismas cuentas; un intento guardado las saca de la cola de las dos."""
    settings.META_ENABLED = True
    made = stuck(world, migrator)
    old_or_new(monkeypatch)
    checked: list[UUID] = []

    def check(organization_id: UUID, pk: UUID) -> str:
        checked.append(pk)
        return "SKIPPED"  # sin Meta: guarda solo el intento, como una comprobación que no terminó

    monkeypatch.setattr(tasks, "check_account", check)
    _old.on = True
    try:
        assert tasks.healthcheck_accounts() == {"SKIPPED": 2}
        assert tasks.healthcheck_accounts() == {}
    finally:
        _old.on = False
    assert sorted(checked) == sorted([made["due_a"], made["due_b"]])
    assert tasks.healthcheck_accounts() == {}  # la nueva tampoco: ya lo intentó


# --- La migración: hacia atrás, los cuerpos exactos y sin las funciones nuevas -----------------


def test_rolling_back_restores_the_exact_previous_bodies_and_drops_the_new_functions(
    migrator: DB,
) -> None:
    ops = [op for op in _0103.Migration.operations if hasattr(op, "old")]
    source = "SELECT p.oid, p.prosrc, p.proconfig::text FROM pg_proc p WHERE p.proname = %s"
    gone = "SELECT to_regprocedure(%s)"
    names = ("channel_accounts_health_open", "messages_queued_open", "messages_sending_open")
    news = [f"public.{n}(uuid, integer)" for n in names]
    now = {op.name: migrator.execute(source, [op.name]).fetchone() for op in ops}
    with as_migrator():
        call_command("migrate", "conversations", _0103.Migration.dependencies[0][1], verbosity=0)
        back = {op.name: migrator.execute(source, [op.name]).fetchone() for op in ops}
        left = [migrator.execute(gone, [n]).fetchone() for n in news]
        call_command("migrate", verbosity=0)
    assert len(ops) == 3 and left == [(None,)] * 3
    for op in ops:
        assert (found := now[op.name]) is not None
        oid, body, config = found
        assert back[op.name] == (oid, f" {op.old.body} ", PATH), op.name  # mismo OID, pg_temp
        assert (body, config) == (f" {op.body} ", PATH)
        assert migrator.execute(source, [op.name]).fetchone() == now[op.name]
