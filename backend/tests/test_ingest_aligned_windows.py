"""F7-13d26 (#1447; ADR-002 §3.3, ADR-029 §3, ADR-033 §7): los conteos de la ingesta solo por una
ventana alineada y cerrada por el reloj de la base, y la purga con el plazo de la base (90 días).
La imagen anterior sigue funcionando sobre el esquema nuevo. PostgreSQL real con `crm_app`."""

import datetime as dt
import threading
from importlib import import_module
from typing import Any

import psycopg
import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, connections

from apps.conversations import ingest_alerts, ingress, tasks
from tests.test_meta_alerts import COUNTS, OLD_COUNTS, W, at, bucket_now, failures, fresh
from tests.test_pipelines_tables import as_migrator
from tests.test_webhook_ingress import force, put

__all__ = ["fresh"]  # la fixture (autouse), para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
_0110 = import_module("apps.conversations.migrations.0110_ingest_counts_aligned_windows")
PATH = '{"search_path=pg_catalog, public, pg_temp"}'
SECOND = dt.timedelta(seconds=1)

# El barrido de `main` (52a83703) tal cual: la imagen anterior llama así a la función anterior.
MAIN_SWEEP = '''
def _bucket(bucket: int, *, latest: bool) -> list[str]:
    start = dt.datetime.fromtimestamp(bucket * WINDOW, dt.UTC)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(_CLAIM, [f"{CLAIM}{bucket}"])
        if cursor.fetchone() is None:
            return []  # ya evaluada (o la evalúa otro barrido ahora)
        end = start + dt.timedelta(seconds=WINDOW)
        cursor.execute("SELECT * FROM public.meta_ingest_counts(%s, %s)", [start, end])
        rows = cursor.fetchall()
        cursor.execute(
            "SELECT failures FROM login_throttles WHERE key = %s", [f"{SIGNATURES}{bucket}"]
        )
        found = cursor.fetchone()
        measured, codes = _measure(rows, int(found[0]) if found else 0)
        if not latest:
            measured.pop(LAG)  # el retraso es de ahora, no de una ventana pasada
        logger.info("meta.ingest.metrics", window_start=start.isoformat(), **measured, codes=codes)
        fired = []
        for name, value in measured.items():
            threshold = max(1, settings.META_ALERTS[name])  # 0 dispararía sin datos
            if value >= threshold:
                _alert(name, value, threshold, start.isoformat(), codes)
                fired.append(name)
        return fired


def sweep() -> list[str]:
    """Evalúa las dos últimas ventanas cerradas que nadie evaluó. Devuelve las alertas emitidas."""
    if not settings.META_ENABLED:
        return []
    current = _current()
    return _bucket(current - 2, latest=False) + _bucket(current - 1, latest=True)
'''


def main_image(current: int) -> Any:
    """El `sweep` de `main` con el resto del módulo de hoy (igual en los dos) y su ventana."""
    space = dict(vars(ingest_alerts))
    exec(MAIN_SWEEP, space)  # noqa: S102 — texto fijo de este archivo
    space["_current"] = lambda: current
    return space["sweep"]


def raw(sql: str, args: list[Any]) -> list[tuple[Any, ...]]:
    with connection.cursor() as cursor:  # `crm_app` sin organización: solo la función ve
        cursor.execute(sql, args)
        return sorted(cursor.fetchall(), key=repr)


def refused(sql: str, args: list[Any]) -> None:
    with connection.cursor() as cursor, pytest.raises(DatabaseError) as error:
        cursor.execute(sql, args)
    cause = error.value.__cause__
    assert cause.sqlstate == "22023", args  # type: ignore[union-attr]
    assert str(cause).startswith("argumentos no válidos"), args  # el mismo, sin cifras


# --- Los conteos -------------------------------------------------------------------------------


def test_the_window_is_the_one_of_the_alerts() -> None:
    assert _0110.WINDOW == ingest_alerts.WINDOW == 300


def test_the_previous_counts_answer_only_an_aligned_closed_window_and_the_same_as_the_new(
    migrator: DB,
) -> None:
    now = bucket_now()
    for bucket in (now - 1, now - 2, now - 5):
        failures(migrator, bucket, 1, 8, *[1] * (bucket % 3))
    for bucket in (now - 1, now - 2, now - 5, now - 9, 0):
        new = raw(COUNTS, [bucket])
        assert new == raw(OLD_COUNTS, [at(bucket, 0), at(bucket + 1, 0)]) and new, bucket
    start, tick = at(now - 1, 0), dt.timedelta(microseconds=1)
    for p_from, p_to in (
        (start, None), (None, start + W * SECOND), (start + tick, start + W * SECOND + tick),
        (start + SECOND, start + W * SECOND), (start, start + W * SECOND - tick),
        (start + SECOND, start + (W + 1) * SECOND), (start, start + (W - 1) * SECOND),
        (start, start + (W + 1) * SECOND), (start, start + 2 * W * SECOND),
        (start - W * SECOND, start + W * SECOND), (start, start + dt.timedelta(days=1)),
        (at(now, 0), at(now + 1, 0)), (at(now + 1, 0), at(now + 2, 0)),  # abierta y futura
        (start - dt.timedelta(hours=1), start + dt.timedelta(minutes=1)),  # las de `main`
        ("-infinity", "infinity"), ("-infinity", start), (start, "infinity"),
        ("infinity", "infinity"), (at(-1, 0), at(0, 0)), ("4713-01-01 BC", "4713-01-01 BC"),
    ):  # fmt: skip
        refused(OLD_COUNTS, [p_from, p_to])


def test_the_window_is_exactly_from_its_start_to_its_end_excluded(migrator: DB) -> None:
    bucket, tick = bucket_now() - 2, dt.timedelta(microseconds=1)
    start, end = at(bucket, 0), at(bucket + 1, 0)
    for n, when in enumerate((start - tick, start, end - tick, end)):
        put(f"edge-{n}")
        migrator.execute(
            "INSERT INTO webhook_failures (ingress_id, attempt, reason, created_at) "
            "SELECT id, 8, 'ERROR', %s FROM webhook_ingress WHERE event_key = %s",
            [when, f"edge-{n}"],
        )
    assert ("ingress_dead", None, 2) in raw(COUNTS, [bucket])  # el inicio y el último instante
    assert ("ingress_dead", None, 1) in raw(COUNTS, [bucket - 1])  # el anterior, hasta `start`
    assert ("ingress_dead", None, 1) in raw(COUNTS, [bucket + 1])  # el siguiente, desde `end`


def test_the_previous_image_sweeps_with_its_own_call_on_the_new_schema(
    migrator: DB, monkeypatch: pytest.MonkeyPatch, fresh: Any
) -> None:
    """Con la ventana del reloj de la base y la gracia (sin parchear la base), y a la vez que la
    nueva: cada ventana se evalúa una vez y cada alerta sale una vez."""
    current = ingest_alerts._current()
    failures(migrator, current - 1, 8)
    failures(migrator, current - 2, 8, 8)
    assert main_image(current)() == ["ingress_dead", "ingress_dead"]  # las dos ventanas
    monkeypatch.setattr(ingest_alerts, "_current", lambda: current)
    assert main_image(current)() == [] and ingest_alerts.sweep() == []  # ya evaluadas
    failures(migrator, current - 3, 8)
    failures(migrator, current - 4, 8)
    barrier, results = threading.Barrier(2), []

    def run(target: Any) -> None:
        try:
            barrier.wait()
            results.append(target())
        finally:
            connections.close_all()

    monkeypatch.setattr(ingest_alerts, "_current", lambda: current - 2)
    targets = (main_image(current - 2), ingest_alerts.sweep)
    workers = [threading.Thread(target=run, args=(target,)) for target in targets]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert sorted(name for fired in results for name in fired) == ["ingress_dead"] * 2
    assert [name for name, _, _ in fresh.messages] == ["meta.alert.ingress_dead"] * 4


# --- La purga ----------------------------------------------------------------------------------


STATES = ("RECEIVED", "PROCESSING", "FAILED", "PROCESSED", "IGNORED", "DEAD")


def aged(migrator: DB) -> set[str]:
    """Un ítem de cada estado a 89 días y otro a 91; devuelve las claves de los de 89."""
    for status in STATES:
        for age in (89, 91):
            key = f"{status}-{age}"
            put(key)
            emptied = ", payload = NULL" if status in ("PROCESSED", "IGNORED") else ""
            force(migrator, key, f"status = '{status}'{emptied}, "
                                 f"received_at = now() - interval '{age} days'")  # fmt: skip
    return {f"{status}-89" for status in STATES}


def kept(migrator: DB) -> set[str]:
    return {k for (k,) in migrator.execute("SELECT event_key FROM webhook_ingress").fetchall()}


def test_the_purge_deletes_every_status_at_ninety_days_and_nothing_younger(migrator: DB) -> None:
    young = aged(migrator)
    assert ingress.purge(100) == len(STATES) and kept(migrator) == young
    assert ingress.purge(100) == 0 and tasks.purge_webhook_ingress() == 0


@pytest.mark.parametrize("days", [1, None, 0, -5, 89, 90, 100000])
def test_the_previous_purge_ignores_the_days_it_is_given(migrator: DB, days: int | None) -> None:
    young = aged(migrator)
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.webhook_ingress_purge(%s, 100)", [days])
        assert cursor.fetchone() == (len(STATES),)
    assert kept(migrator) == young


def test_the_previous_purge_keeps_its_batch_cap(migrator: DB) -> None:
    aged(migrator)
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.webhook_ingress_purge(90, 1)")
        assert cursor.fetchone() == (1,)
        cursor.execute("SELECT public.webhook_ingress_purge(1, NULL)")
        assert cursor.fetchone() == (len(STATES) - 1,)


def test_the_new_purge_is_locked_down_and_the_runtime_cannot_delete_by_itself(
    migrator: DB,
) -> None:
    shape = (
        "SELECT p.prosecdef, pg_get_userbyid(p.proowner), p.proconfig::text, p.provolatile,"
        " has_function_privilege('public', p.oid, 'EXECUTE'),"
        " has_function_privilege('crm_app', p.oid, 'EXECUTE') FROM pg_proc p WHERE p.oid = %s"
        "::regprocedure"
    )
    for signature in ("webhook_ingress_purge_expired(integer)",
                      "webhook_ingress_purge(integer, integer)"):  # fmt: skip
        row = migrator.execute(shape, [f"public.{signature}"]).fetchone()
        assert row == (True, "crm_migrator", PATH, "v", False, True), signature
    for table in ("webhook_ingress", "webhook_failures"):
        with connection.cursor() as cursor, pytest.raises(DatabaseError, match="permission"):
            cursor.execute(f"DELETE FROM {table}")  # noqa: S608
        connection.close()


# --- La migración hacia atrás ------------------------------------------------------------------


def test_rolling_back_restores_the_exact_previous_bodies_and_drops_the_new_functions(
    migrator: DB,
) -> None:
    redefined = [op for op in _0110.Migration.operations if hasattr(op, "old")]
    source = "SELECT p.oid, p.prosrc, p.proconfig::text FROM pg_proc p WHERE p.proname = %s"
    news = ["public.meta_ingest_window_counts(bigint)",
            "public.webhook_ingress_purge_expired(integer)"]  # fmt: skip
    now = {op.name: migrator.execute(source, [op.name]).fetchone() for op in redefined}
    with as_migrator():
        call_command("migrate", "conversations", _0110.Migration.dependencies[0][1], verbosity=0)
        back = {op.name: migrator.execute(source, [op.name]).fetchone() for op in redefined}
        left = [migrator.execute("SELECT to_regprocedure(%s)", [n]).fetchone() for n in news]
        call_command("migrate", verbosity=0)
    assert len(redefined) == 2 and left == [(None,)] * 2
    for op in redefined:
        assert (found := now[op.name]) is not None
        oid, body, config = found
        assert back[op.name] == (oid, f" {op.old.body} ", PATH), op.name  # mismo OID
        assert (body, config) == (f" {op.body} ", PATH)
        assert migrator.execute(source, [op.name]).fetchone() == now[op.name]
