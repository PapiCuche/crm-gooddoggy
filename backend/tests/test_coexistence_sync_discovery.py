"""F7-13d23 (#1429; ADR-032, ADR-002 §3.3, ADR-033 §7): la búsqueda de las sincronizaciones de la
coexistencia que la pasada de los plazos visita. Ninguna función que `crm_app` pueda llamar filtra
por un plazo que elige quien llama (los plazos los aplica `syncs.close_stale` en el scope de cada
organización), y una cuenta que falla en cada pasada no deja sin turno a las demás (páginas por id
con un cursor). PostgreSQL real con `crm_app`; sin Meta."""

import logging
import threading
from importlib import import_module
from itertools import count
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.core.management import call_command
from django.db import connection, connections

from apps.conversations import syncs, tasks
from apps.conversations.syncs import close_stale, deadlines, logger
from core.tenancy.context import TenantContext
from core.tenancy.scope import tenant_scope
from tests.test_coexistence_sync_deadlines import DAY, age, expired, never_meta, number, states
from tests.test_coexistence_webhook import coex
from tests.test_pipelines_tables import as_migrator

__all__ = ["never_meta"]  # el fixture, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
_0089 = import_module("apps.conversations.migrations.0089_coexistence_sync_deadlines")
_0100 = import_module("apps.conversations.migrations.0100_coexistence_sync_open")
OPEN = "SELECT * FROM public.channel_accounts_sync_open(%s, %s)"
OLD = "SELECT * FROM public.channel_accounts_sync_due(%s::interval, %s::interval, %s)"
CATALOG = (
    "SELECT p.proname, pg_get_function_identity_arguments(p.oid), pg_get_function_result(p.oid),"
    " p.prosecdef, pg_get_userbyid(p.proowner), p.provolatile, p.proconfig::text,"
    " has_function_privilege('crm_app', p.oid, 'EXECUTE'),"
    " has_function_privilege('public', p.oid, 'EXECUTE') FROM pg_proc p"
    " WHERE p.proname IN ('channel_accounts_sync_open', 'channel_accounts_sync_due') ORDER BY 1"
)
SOURCE = "SELECT p.oid, p.prosrc FROM pg_proc p WHERE p.proname = 'channel_accounts_sync_due'"


@pytest.fixture(autouse=True)
def fresh_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    """El cursor vive en la memoria del proceso: cada prueba empieza desde el principio."""
    monkeypatch.setattr(syncs, "_NEXT", {"after": None})


def raw(sql: str, args: list[Any]) -> list[tuple[UUID, UUID]]:
    with connection.cursor() as cursor:  # `crm_app` sin organización: solo la función ve
        cursor.execute(sql, args)
        assert [c.name for c in cursor.description] == ["org", "account"]  # solo ids
        return [(UUID(str(o)), UUID(str(a))) for o, a in cursor.fetchall()]


def failing(*bad: UUID) -> Any:
    def flaky(scope: Any, account_id: UUID) -> int:
        if account_id in bad:
            raise RuntimeError(f"texto del error {account_id}")
        return close_stale(scope, account_id)

    return flaky


def due_three(orgs: dict[str, UUID], migrator: DB) -> list[tuple[UUID, UUID]]:
    """Tres cuentas con la libreta vencida (dos organizaciones), en el orden de la función (id)."""
    made = [(orgs[o], coex(orgs[o], **number(n), contacts_sync_state="REQUESTED"))
            for n, o in enumerate("ABA")]  # fmt: skip
    for _, pk in made:
        age(migrator, pk, "contacts", 8 * DAY)
    return sorted(made, key=lambda pair: pair[1])


# --- La función: solo ids de cuentas vivas en coexistencia con algo abierto, sin plazos ---------


def test_both_functions_list_open_syncs_by_id_whatever_deadline_the_caller_picks(
    orgs: dict[str, UUID], migrator: DB
) -> None:
    a, b = orgs["A"], orgs["B"]
    now = coex(a, history_sync_state="REQUESTED")  # pedida ahora mismo: también abierta
    other = coex(b, **number(1), contacts_sync_state="IN_PROGRESS")
    both = coex(a, **number(2), history_sync_state="IN_PROGRESS", contacts_sync_state="REQUESTED")
    gone = coex(a, **number(3), contacts_sync_state="REQUESTED")
    coex(a, **number(4), history_sync_state="COMPLETE", contacts_sync_state="EXPIRED")
    coex(a, **number(5), history_sync_state="DECLINED")
    coex(b, **number(6))  # sin pedir nada
    age(migrator, both, "history", 40 * DAY)
    migrator.execute("UPDATE channel_accounts SET deleted_at = now() WHERE id = %s", [gone])
    wanted = sorted([(a, now), (b, other), (a, both)], key=lambda pair: pair[1])
    assert raw(OPEN, [None, 10]) == wanted == syncs.due() == syncs.due(None, 500)
    for wait in (None, "0", "-3 days", "1 day", "7 days", "100000 days"):  # el plazo, ignorado
        assert raw(OLD, [wait, wait, 10]) == wanted, wait
    assert raw(OPEN, [wanted[0][1], 10]) == wanted[1:]  # página siguiente: id mayor
    assert raw(OPEN, [wanted[2][1], 10]) == []
    for limit, found in ((1, 1), (2, 2), (0, 0), (-5, 0), (None, 0)):
        assert raw(OPEN, [None, limit]) == wanted[:found], limit
        assert raw(OLD, ["7 days", "30 days", limit]) == wanted[:found], limit
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM channel_accounts")
        assert cursor.fetchone() == (0,)  # RLS: la tabla, sin organización, no se ve
    path = '{"search_path=pg_catalog, public, pg_temp"}'
    assert migrator.execute(CATALOG).fetchall() == [
        ("channel_accounts_sync_due", "p_wait interval, p_run interval, p_limit integer",
         "TABLE(org uuid, account uuid)", True, "crm_migrator", "s", path, True, False),
        ("channel_accounts_sync_open", "p_after uuid, p_limit integer",
         "TABLE(org uuid, account uuid)", True, "crm_migrator", "s", path, True, False),
    ]  # fmt: skip


# --- La pasada: todas las páginas, y un fallo nunca deja sin turno a las demás ------------------


def test_one_pass_walks_every_page_with_a_small_cap(
    orgs: dict[str, UUID], migrator: DB, never_meta: None
) -> None:
    made = due_three(orgs, migrator)
    assert syncs.sweep(limit=1) == {"accounts": 3, "closed": 3, "failed": 0}
    assert all(states(org, pk)[0] == "EXPIRED" for org, pk in made)
    assert syncs._NEXT == {"after": None}  # terminó: la siguiente empieza desde el principio
    assert syncs.sweep(limit=1) == {"accounts": 0, "closed": 0, "failed": 0}


@pytest.mark.parametrize("position", [0, 1, 2])
def test_an_account_that_fails_every_pass_never_starves_the_others(
    position: int, orgs: dict[str, UUID], migrator: DB, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, never_meta: None,
) -> None:  # fmt: skip
    """Con páginas de una cuenta y una sola página por pasada: el cursor avanza también sobre la que
    falla, así que cada cuenta tiene turno al menos cada tantas pasadas como cuentas abiertas."""
    caplog.set_level(logging.INFO)
    made = due_three(orgs, migrator)
    bad = made[position][1]
    monkeypatch.setattr(syncs, "close_stale", failing(bad))
    monkeypatch.setattr(syncs, "SWEEP_PAGES", 1)
    passes = [syncs.sweep(limit=1) for _ in made]
    assert (
        sorted(p["failed"] for p in passes) == [0, 0, 1] and sum(p["closed"] for p in passes) == 2
    )
    assert [states(org, pk)[0] for org, pk in made] == [
        "REQUESTED" if pk == bad else "EXPIRED" for _, pk in made
    ]
    assert syncs.sweep(limit=1) == {"accounts": 0, "closed": 0, "failed": 0}  # final: vuelve
    assert syncs.sweep(limit=1) == {"accounts": 1, "closed": 0, "failed": 1}  # y la reintenta
    alerts = [r for r in caplog.records if "channel.alert.sync_sweep_failed" in r.getMessage()]
    assert len(alerts) == 2 and {r.levelno for r in alerts} == {logging.ERROR}
    assert all(str(pk) not in caplog.text for _, pk in made)
    assert "texto del error" not in caplog.text


def test_a_pass_with_failures_alerts_with_figures_only(
    orgs: dict[str, UUID], migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = due_three(orgs, migrator)
    monkeypatch.setattr(syncs, "close_stale", failing(made[0][1], made[2][1]))
    seen: list[tuple[str, str, dict[str, Any]]] = []
    for level in ("info", "error"):
        monkeypatch.setattr(
            logger, level, lambda event, _l=level, **kw: seen.append((_l, event, kw))
        )
    assert syncs.sweep() == {"accounts": 3, "closed": 1, "failed": 2}
    alert = {"accounts": 3, "closed": 1, "failed": 2, "pages": 1, "partial": False}
    assert seen[-2:] == [("info", "channel.sync_sweep", alert),
                         ("error", "channel.alert.sync_sweep_failed", alert)]  # fmt: skip
    assert seen[:-2] == [("error", "channel.sync_close_failed", {"error": "RuntimeError"})] * 2
    monkeypatch.setattr(syncs, "close_stale", close_stale)
    seen.clear()
    assert syncs.sweep() == {"accounts": 2, "closed": 2, "failed": 0}
    assert [s[1] for s in seen] == ["channel.sync_sweep"]  # sin fallos, sin alerta


def test_the_time_budget_stops_the_pass_and_the_next_one_resumes_from_its_cursor(
    orgs: dict[str, UUID], migrator: DB, monkeypatch: pytest.MonkeyPatch, never_meta: None
) -> None:
    """Un reloj inyectado (sin esperar de verdad): pasado el presupuesto, la pasada para tras la
    página en curso y la siguiente sigue donde quedó."""
    made = due_three(orgs, migrator)
    ticks = count(step=syncs.SWEEP_BUDGET)  # cada lectura del reloj agota el presupuesto
    clock = lambda: float(next(ticks))  # noqa: E731
    assert syncs.sweep(limit=1, clock=clock) == {"accounts": 1, "closed": 1, "failed": 0}
    assert syncs._NEXT == {"after": made[0][1]}
    assert [states(org, pk)[0] for org, pk in made] == ["EXPIRED", "REQUESTED", "REQUESTED"]
    assert syncs.sweep(limit=1, clock=clock)["closed"] == 1
    assert states(*made[1])[0] == "EXPIRED" and states(*made[2])[0] == "REQUESTED"
    assert syncs.sweep(limit=1)["closed"] == 1  # reloj real: termina


def test_the_page_cap_bounds_one_pass(
    orgs: dict[str, UUID], migrator: DB, monkeypatch: pytest.MonkeyPatch, never_meta: None
) -> None:
    made = due_three(orgs, migrator)
    monkeypatch.setattr(syncs, "SWEEP_PAGES", 2)
    assert syncs.sweep(limit=1) == {"accounts": 2, "closed": 2, "failed": 0}
    assert syncs._NEXT == {"after": made[1][1]}
    assert syncs.sweep(limit=1) == {"accounts": 1, "closed": 1, "failed": 0}
    assert syncs._NEXT == {"after": None}


def clones(migrator: DB, source: UUID, n: int) -> None:
    """`n` copias de la cuenta (como el dueño del esquema, sin guardias), `ERROR`, sin token."""
    names = migrator.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public'"
        " AND table_name = 'channel_accounts' ORDER BY ordinal_position"
    ).fetchall()
    cols = [name for (name,) in names]
    pick = {"id": "uuidv7()", "credential_id": "NULL", "status": "'ERROR'",
            "external_account_id": "'1000000009' || lpad(n::text, 5, '0')"}  # fmt: skip
    migrator.execute("ALTER TABLE channel_accounts DISABLE TRIGGER USER")
    try:
        migrator.execute(
            f"INSERT INTO channel_accounts ({', '.join(cols)}) SELECT"  # noqa: S608
            f" {', '.join(pick.get(c, c) for c in cols)} FROM channel_accounts,"
            " generate_series(1, %s) n WHERE id = %s", [n, source],
        )  # fmt: skip
    finally:
        migrator.execute("ALTER TABLE channel_accounts ENABLE TRIGGER USER")


def test_a_full_page_at_the_function_cap_is_not_taken_for_the_end(
    orgs: dict[str, UUID], migrator: DB, never_meta: None
) -> None:
    clones(migrator, coex(orgs["A"], contacts_sync_state="REQUESTED"), 501)
    assert len(raw(OPEN, [None, 10**6])) == len(raw(OLD, ["7 days", "30 days", 10**6])) == 500
    assert syncs.sweep(limit=10**6) == {"accounts": 502, "closed": 0, "failed": 0}
    assert syncs._NEXT == {"after": None}


def test_an_account_still_within_its_deadline_is_visited_but_never_closed(
    orgs: dict[str, UUID], migrator: DB, never_meta: None
) -> None:
    fresh = coex(orgs["A"], history_sync_state="REQUESTED", contacts_sync_state="IN_PROGRESS")
    age(migrator, fresh, "history", 7 * DAY - 60)
    age(migrator, fresh, "contacts", 30 * DAY - 60)
    assert tasks.close_stale_syncs() == {"accounts": 1, "closed": 0, "failed": 0}
    assert states(orgs["A"], fresh) == ("IN_PROGRESS", "REQUESTED") and expired(migrator) == []


# --- La imagen anterior sobre el esquema nuevo (ADR-033 §7) -------------------------------------


def old_due(limit: int = 500) -> list[tuple[UUID, UUID]]:
    """`syncs.due` de `main` (F7-13d6), tal cual."""
    wait: list[Any] = [*deadlines().values(), limit]
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM public.channel_accounts_sync_due(%s, %s, %s)", wait)
        return [(UUID(str(org)), UUID(str(account))) for org, account in cursor.fetchall()]


def old_sweep(limit: int = 500) -> dict[str, int]:
    """`syncs.sweep` de `main` (F7-13d6), tal cual (con su `close_stale`, que no cambia)."""
    done = {"accounts": 0, "closed": 0, "failed": 0}
    for organization_id, account_id in old_due(limit):
        ctx = TenantContext(organization_id, "celery")
        done["accounts"] += 1
        try:
            with tenant_scope(ctx):
                done["closed"] += close_stale(ctx, account_id)
        except Exception as error:  # noqa: BLE001
            logger.error("channel.sync_close_failed", error=type(error).__name__)
            done["failed"] += 1
    logger.info("channel.sync_sweep", **done)
    return done


def mixed(orgs: dict[str, UUID], migrator: DB) -> dict[str, UUID]:
    found = {
        "late": coex(orgs["A"], contacts_sync_state="REQUESTED", history_sync_state="IN_PROGRESS"),
        "fresh": coex(orgs["A"], **number(1), history_sync_state="REQUESTED"),
        "other": coex(orgs["B"], **number(2), history_sync_state="REQUESTED"),
    }
    for name, kind, seconds in (
        ("late", "contacts", 7 * DAY + 60),
        ("late", "history", 31 * DAY),
        ("fresh", "history", 7 * DAY - 60),
        ("other", "history", 8 * DAY),
    ):
        age(migrator, found[name], kind, seconds)  # fmt: skip
    return found


def test_the_previous_image_still_closes_exactly_what_is_due_on_the_new_schema(
    orgs: dict[str, UUID], migrator: DB, never_meta: None
) -> None:
    found = mixed(orgs, migrator)
    assert old_sweep() == {"accounts": 3, "closed": 3, "failed": 0}  # visita también la abierta
    assert states(orgs["A"], found["late"]) == ("EXPIRED", "EXPIRED")
    assert states(orgs["A"], found["fresh"]) == ("NOT_REQUESTED", "REQUESTED")  # aún no
    assert states(orgs["B"], found["other"])[1] == "EXPIRED"
    assert len(expired(migrator)) == 3
    assert old_sweep() == {"accounts": 1, "closed": 0, "failed": 0}  # una sola vez
    assert (
        syncs.sweep() == {"accounts": 1, "closed": 0, "failed": 0} and len(expired(migrator)) == 3
    )


def test_previous_and_new_passes_at_once_close_each_sync_exactly_once(
    orgs: dict[str, UUID], migrator: DB, never_meta: None
) -> None:
    found = mixed(orgs, migrator)
    out: list[dict[str, int]] = []
    barrier = threading.Barrier(4)

    def run(target: Any) -> None:
        try:
            barrier.wait()
            out.append(target())
        finally:
            connections.close_all()

    workers = [threading.Thread(target=run, args=(t,)) for t in (old_sweep, syncs.sweep) * 2]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert len(out) == 4 and sum(r["closed"] for r in out) == 3 and len(expired(migrator)) == 3
    assert sum(r["failed"] for r in out) == 0
    assert states(orgs["A"], found["fresh"]) == ("NOT_REQUESTED", "REQUESTED")


# --- La migración: hacia atrás, el cuerpo exacto de la `0089` y sin la función nueva -------------


def test_rolling_back_restores_the_exact_0089_discovery_and_drops_the_new_function(
    migrator: DB,
) -> None:
    exists = "SELECT to_regprocedure('public.channel_accounts_sync_open(uuid,integer)')"
    before, catalog = migrator.execute(SOURCE).fetchone(), migrator.execute(CATALOG).fetchall()
    assert before is not None
    oid, now = before
    with as_migrator():
        call_command("migrate", "conversations", _0100.Migration.dependencies[0][1], verbosity=0)
        old, gone = migrator.execute(SOURCE).fetchone(), migrator.execute(exists).fetchone()
        old_catalog = migrator.execute(CATALOG).fetchall()
        call_command("migrate", verbosity=0)
    assert old == (oid, f" {_0089.DISCOVER} ") and gone == (None,)  # mismo OID, cuerpo de 0089
    assert old_catalog == catalog[:1]  # dueño, permisos y `search_path`, como antes
    assert migrator.execute(SOURCE).fetchone() == (oid, now) == (oid, f" {_0100.OLD_BODY} ")
    assert migrator.execute(CATALOG).fetchall() == catalog
