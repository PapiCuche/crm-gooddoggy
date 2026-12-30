"""F7-11a: métricas y alertas mínimas de la ingesta de Meta (`apps.conversations.ingest_alerts`,
migraciones `0031`, `0032` y `0110`; ADR-011, ADR-029 §3). PostgreSQL real con `crm_app` y el
simulador de Meta. La base solo cuenta ventanas ya cerradas (F7-13d26): lo de la ventana en curso se
fecha atrás antes de barrer."""

import datetime as dt
import logging
import os
import sys
import threading
from collections import deque
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.conf import settings
from django.db import DatabaseError, InterfaceError, connection, connections
from django.utils import timezone

from apps.conversations import ingest_alerts, ingress, tasks
from core.observability import reporting
from core.observability.logging import json_formatter
from core.redaction import redact
from tests.meta_sim import webhooks
from tests.meta_sim.webhooks import CUSTOMER, TEST_APP_SECRET
from tests.test_conversations_tables import conversation, message, world
from tests.test_meta_webhook import channel, post
from tests.test_webhook_ingress import put, text
from tests.test_whatsapp_account import make

__all__ = ["channel", "world"]  # las fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
W = ingest_alerts.WINDOW
SECOND = dt.timedelta(seconds=1)
COUNTS = "SELECT * FROM public.meta_ingest_window_counts(%s)"
OLD_COUNTS = "SELECT * FROM public.meta_ingest_counts(%s, %s)"  # la de la imagen anterior
PRIVATE = "Texto privado del cliente 987654321"
WRONG = "meta-sim-wrong-app-secret-not-real"  # noqa: S105 — ficticio
ALL = {"signature_invalid", "ingress_failed", "ingress_dead", "ingress_lag_seconds",
       "outbound_failed", "token_invalid_count"}  # fmt: skip


class Spy:
    def __init__(self) -> None:
        self.messages: list[tuple[str, dict[str, Any], list[str]]] = []

    def capture_message(self, message: str, context: Any = None, fingerprint: Any = None) -> None:
        self.messages.append((message, dict(context or {}), list(fingerprint or [])))


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Spy:
    """El contador del proceso a cero, el canal encendido, un reloj fijo y un reporte espía."""
    monkeypatch.setattr(ingest_alerts, "_pending", 0)
    monkeypatch.setattr(ingest_alerts, "_last_flush", 0.0)
    monkeypatch.setattr(ingest_alerts, "_now", lambda: 1000.0)
    settings.META_ENABLED = True
    spy = Spy()
    monkeypatch.setattr(reporting, "reporter", lambda: spy)
    return spy


def bucket_now() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT floor(extract(epoch FROM now()) / %s)::bigint", [W])
        return int(cursor.fetchone()[0])


def at(bucket: int, seconds: int = 10) -> dt.datetime:
    return dt.datetime.fromtimestamp(bucket * W + seconds, dt.UTC)


def sweep(monkeypatch: pytest.MonkeyPatch, current: int) -> list[str]:
    monkeypatch.setattr(ingest_alerts, "_current", lambda: current)
    return list(tasks.meta_alerts())


def failures(migrator: DB, bucket: int, *attempts: int) -> None:
    """Filas de `webhook_failures` dentro de la ventana `bucket` (un ítem cada una)."""
    for n, attempt in enumerate(attempts):
        key = f"wa:msg:f{bucket}-{n}"
        put(key)
        migrator.execute(
            "INSERT INTO webhook_failures (ingress_id, attempt, reason, created_at) "
            "SELECT id, %s, 'ERROR', %s FROM webhook_ingress WHERE event_key = %s",
            [attempt, at(bucket), key],
        )


def failed_sends(
    world: SimpleNamespace, migrator: DB, bucket: int, *codes: str, when: Any = None
) -> None:
    """Envíos fallidos a `when` (o en la ventana `bucket`), de una vez: un `FAILED` no cambia de
    hora después (`messages_failure_settled`, F7b-15)."""
    if (convo := getattr(world, "convo", None)) is None:  # una conversación abierta por contacto
        world.convo = convo = conversation(world.a, world.contact_a, world.account_a)
    for code in codes:
        sent = message(
            world.a, convo, direction="OUTBOUND", sender_type="USER", body=PRIVATE,
            sender_user_id=world.ana.pk, delivery_status="QUEUED",
        )  # fmt: skip
        migrator.execute(
            "UPDATE messages SET delivery_status = 'FAILED', provider_error_code = %s, "
            "failed_at = %s WHERE id = %s",
            [code, when or at(bucket), sent.pk],
        )


def token_invalid(org: UUID, migrator: DB, bucket: int, number: str) -> None:
    account = make(org, external_account_id=number, status="ERROR", status_detail="TOKEN_INVALID")
    migrator.execute(
        "UPDATE channel_accounts SET updated_at = %s WHERE id = %s", [at(bucket), account.pk]
    )


def signatures(migrator: DB, bucket: int, count: int) -> None:
    migrator.execute(
        "INSERT INTO login_throttles (key, failures, updated_at) VALUES (%s, %s, now())",
        [f"mwh:sig:{bucket}", count],
    )


def back(migrator: DB, windows: int) -> None:
    """Fecha `windows` ventanas atrás los fallos de la ingesta y los contadores de firmas: la base
    solo cuenta ventanas cerradas y su reloj no se mueve."""
    migrator.execute(
        "UPDATE webhook_failures SET created_at = created_at - make_interval(secs => %s)",
        [windows * W],
    )
    migrator.execute(
        "UPDATE login_throttles SET key = 'mwh:sig:' || (substr(key, 9)::bigint - %s)"
        " WHERE key LIKE 'mwh:sig:%%'",
        [windows],
    )


def lagging(migrator: DB, seconds: int) -> None:
    put("wa:msg:late")
    migrator.execute(
        "UPDATE webhook_ingress SET next_attempt_at = now() - make_interval(secs => %s) "
        "WHERE event_key = 'wa:msg:late'",
        [seconds],
    )


def everything(world: SimpleNamespace, migrator: DB, bucket: int, short: int) -> None:
    """Cada métrica justo en su umbral por omisión, menos `short`."""
    limits = settings.META_ALERTS
    signatures(migrator, bucket, limits["signature_invalid"] - short)
    failures(migrator, bucket, *[1] * (limits["ingress_failed"] - short))
    failures(migrator, bucket, *[8] * (limits["ingress_dead"] - short))
    failed_sends(world, migrator, bucket, *["TOKEN_INVALID"] * (limits["outbound_failed"] - short))
    for n in range(limits["token_invalid_count"] - short):
        token_invalid(world.a, migrator, bucket, f"5550000{bucket % 1000:03d}{n}")
    lagging(migrator, limits["ingress_lag_seconds"] - short * 120)


def test_without_data_nothing_fires_and_each_window_is_measured_once(
    monkeypatch: pytest.MonkeyPatch, fresh: Spy, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    now = bucket_now()
    assert sweep(monkeypatch, now) == [] and fresh.messages == []
    assert caplog.text.count("meta.ingest.metrics") == 2  # las dos últimas ventanas cerradas
    assert sweep(monkeypatch, now) == [] and caplog.text.count("meta.ingest.metrics") == 2
    assert "meta.alert" not in caplog.text


def test_below_every_threshold_nothing_fires_and_at_each_threshold_each_fires_once(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch, fresh: Spy,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    now = bucket_now()
    everything(world, migrator, now - 4, short=1)
    assert sweep(monkeypatch, now - 3) == []  # un punto por debajo de cada umbral
    migrator.execute("DELETE FROM webhook_ingress WHERE event_key = 'wa:msg:late'")
    everything(world, migrator, now - 1, short=0)
    assert sorted(sweep(monkeypatch, now)) == sorted(ALL)
    assert sweep(monkeypatch, now) == [] and sweep(monkeypatch, now - 1) == []  # nunca dos veces
    names = [name for name, _, _ in fresh.messages]
    assert sorted(names) == sorted(f"meta.alert.{name}" for name in ALL)
    assert all(fingerprint == [name] for name, _, fingerprint in fresh.messages)  # agrupa
    context = {name: ctx for name, ctx, _ in fresh.messages}
    assert context["meta.alert.ingress_dead"]["count"] == 1
    assert context["meta.alert.outbound_failed"]["codes"] == [["TOKEN_INVALID", 1]]
    # Tras el redactor (el de los logs y el de Sentry), el código sigue a la vista.
    assert redact(context["meta.alert.outbound_failed"])["codes"] == [["TOKEN_INVALID", 1]]
    record = next(r for r in caplog.records if "meta.alert.outbound_failed" in str(r.msg))
    assert '"codes": [["TOKEN_INVALID", 1]]' in json_formatter().format(record)  # el JSON real


def test_a_window_that_was_skipped_is_caught_up_but_the_lag_only_counts_now(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = bucket_now()
    failures(migrator, now - 3, 8)
    lagging(migrator, 3600)
    # Beat se saltó la ventana `now - 3`: la recoge la pasada siguiente, y el retraso sale una vez.
    assert sweep(monkeypatch, now - 1) == ["ingress_dead", "ingress_lag_seconds"]
    assert sweep(monkeypatch, now) == ["ingress_lag_seconds"]  # sigue parada: otra ventana


def test_policy_refusals_are_measured_but_never_alert_and_a_raised_threshold_holds(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, settings: Any,
) -> None:  # fmt: skip
    caplog.set_level(logging.INFO)
    now = bucket_now()
    failed_sends(world, migrator, now - 3, *settings.META_ALERT_QUIET_CODES)
    assert sweep(monkeypatch, now - 2) == [] and "WINDOW_CLOSED" in caplog.text  # sin alerta
    settings.META_ALERTS = settings.META_ALERTS | {"outbound_failed": 3}
    failed_sends(world, migrator, now - 2, "PROVIDER_ERROR", "PROVIDER_ERROR")
    assert sweep(monkeypatch, now - 1) == []  # 2 de 3
    settings.META_ALERTS = settings.META_ALERTS | {"outbound_failed": 0, "ingress_dead": 0}
    assert sweep(monkeypatch, now) == []  # un umbral a 0 no dispara sin datos


def test_a_burst_of_bad_signatures_through_the_webhook_counts_without_a_write_per_request(
    migrator: DB, monkeypatch: pytest.MonkeyPatch, fresh: Spy
) -> None:
    body = webhooks.encode(webhooks.envelope(webhooks.value(messages=[text("wamid.1")])))
    bad = webhooks.deliver(body, secret=WRONG)
    writes: list[str] = []
    real, before = connection.cursor, bucket_now()

    def counting() -> Any:
        writes.append("w")
        return real()

    monkeypatch.setattr(connection, "cursor", counting)
    statuses = {post(bad).status_code for _ in range(25)}  # un mismo segundo del proceso
    assert statuses == {401} and writes == ["w"]  # solo la primera llega a la base
    monkeypatch.setattr(ingest_alerts, "_now", lambda: 1001.0)
    assert post(bad).status_code == 401 and writes == ["w", "w"]  # el resto, al pasar el segundo
    monkeypatch.undo()
    monkeypatch.setattr(reporting, "reporter", lambda: fresh)
    found = migrator.execute(
        "SELECT key, failures FROM login_throttles WHERE key LIKE 'mwh:sig:%%'"
    ).fetchall()
    assert len(found) == 1 and found[0][1] == 26
    bucket = int(found[0][0].removeprefix("mwh:sig:"))
    assert bucket in (before, bucket_now())  # la ventana en curso, y vence al acabar esta
    assert migrator.execute(
        "SELECT updated_at FROM login_throttles WHERE key = %s", [found[0][0]]
    ).fetchone() == (at(bucket + 1, 0),)
    back(migrator, 1)  # la base solo cuenta una ventana cerrada
    assert sweep(monkeypatch, bucket) == ["signature_invalid"]
    assert post(webhooks.deliver(body)).status_code == 200  # una firma buena no cuenta
    assert migrator.execute("SELECT sum(failures) FROM login_throttles WHERE key LIKE 'mwh:sig:%%'"
                            ).fetchone() == (26,)  # fmt: skip


@pytest.mark.parametrize("error", [DatabaseError, InterfaceError])
def test_a_database_that_cannot_count_never_changes_the_401(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: type[Exception]
) -> None:
    def down(*args: Any, **kwargs: Any) -> Any:
        raise error("sin base")

    monkeypatch.setattr(connection, "cursor", down)
    body = webhooks.encode(webhooks.envelope(webhooks.value(messages=[text("wamid.1")])))
    response = post(webhooks.deliver(body, signature="sha256=" + "0" * 64))
    assert (response.status_code, response.content) == (401, b"")
    assert "meta.webhook.count_failed" in caplog.text


def test_the_acceptance_with_the_simulator_a_dead_a_burst_and_a_failed_send_alert_once(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch, fresh: Spy,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG)
    body = webhooks.encode(webhooks.envelope(webhooks.value(messages=[text("wamid.9", PRIVATE)])))
    for n in range(settings.META_ALERTS["signature_invalid"]):
        monkeypatch.setattr(ingest_alerts, "_now", lambda n=n: 2000.0 + n)  # un segundo cada una
        assert post(webhooks.deliver(body, secret=WRONG)).status_code == 401
    assert post(webhooks.deliver(body)).status_code == 200  # firmado: se guarda
    migrator.execute("UPDATE webhook_ingress SET attempts = 7")
    claimed = ingress.claim()
    assert [ingress.mark(item, "FAILED", reason="ERROR") for item in claimed] == ["DEAD"]
    failed_sends(world, migrator, 0, "PROVIDER_ERROR", when=timezone.now() - 2 * W * SECOND)
    now = bucket_now()  # todo lo de arriba, en la ventana en curso o la anterior
    back(migrator, 2)  # y dos ventanas atrás: la base solo cuenta las cerradas
    fired = sweep(monkeypatch, now - 1) + sweep(monkeypatch, now)
    assert sorted(fired) == ["ingress_dead", "outbound_failed", "signature_invalid"]
    assert sweep(monkeypatch, now) == []
    leaks = (PRIVATE, CUSTOMER, "wamid.9", TEST_APP_SECRET, WRONG, "Cliente de prueba")
    for leak in leaks:
        assert leak not in caplog.text and leak not in str(fresh.messages), leak


def test_two_sweeps_at_once_alert_once(
    migrator: DB, monkeypatch: pytest.MonkeyPatch, fresh: Spy
) -> None:
    now = bucket_now()
    failures(migrator, now - 1, 8)
    monkeypatch.setattr(ingest_alerts, "_current", lambda: now)
    barrier, results = threading.Barrier(2), []

    def run() -> None:
        try:
            barrier.wait()
            results.append(ingest_alerts.sweep())
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [[], ["ingress_dead"]] and len(fresh.messages) == 1


def test_a_broken_reporter_never_stops_the_other_alerts_nor_the_log(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    class Broken:
        def capture_message(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("sin Sentry")

    monkeypatch.setattr(reporting, "reporter", lambda: Broken())
    now = bucket_now()
    failures(migrator, now - 1, 8)
    failed_sends(world, migrator, now - 1, "RATE_LIMITED")
    assert sweep(monkeypatch, now) == ["ingress_dead", "outbound_failed"]
    assert caplog.text.count("meta.alert.report_failed") == 2
    assert "meta.alert.ingress_dead" in caplog.text and "ERROR" in caplog.text


def test_with_the_channel_off_the_sweep_does_nothing(
    migrator: DB, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    settings.META_ENABLED = False
    failures(migrator, bucket_now() - 1, 8)
    assert sweep(monkeypatch, bucket_now()) == []
    assert migrator.execute("SELECT count(*) FROM login_throttles").fetchone() == (0,)


def test_the_counts_function_refuses_a_window_it_cannot_trust() -> None:
    """Solo una ventana cerrada por el reloj de la base: ni la en curso, ni futura, ni `NULL`."""
    now = bucket_now()
    for window in (None, -1, -(10**15), now, now + 1, 10**15):
        with connection.cursor() as cursor, pytest.raises(DatabaseError) as error:
            cursor.execute(COUNTS, [window])
        assert error.value.__cause__.sqlstate == "22023", window  # type: ignore[union-attr]
        assert str(error.value.__cause__).startswith("argumentos no válidos")  # sin cifras
    with connection.cursor() as cursor:
        cursor.execute(COUNTS, [now - 1])  # la última cerrada, y la más vieja posible
        cursor.execute(COUNTS, [0])


def test_the_counts_function_gives_only_counts_and_closed_codes_and_is_locked_down(
    world: SimpleNamespace, migrator: DB
) -> None:
    now = bucket_now()
    failures(migrator, now - 1, 1, 8)
    failed_sends(world, migrator, now - 1, "PROVIDER_ERROR")
    failed_sends(world, migrator, now - 1, "RATE_LIMITED", when=at(now, 0))  # al cerrar: siguiente
    token_invalid(world.a, migrator, now - 1, "555000000099")  # cuenta, pero sin código
    other = make(  # otro motivo: no cuenta. Con su WABA: uno es de una sola organización
        world.b,
        status="ERROR",
        status_detail="PROVIDER_ERROR",
        external_parent_id="100000000000005",
    )
    migrator.execute(
        "UPDATE channel_accounts SET updated_at = %s WHERE id = %s", [at(now - 1), other.pk]
    )
    put("wa:msg:later")  # un reintento programado para dentro de una hora no es retraso
    migrator.execute(
        "UPDATE webhook_ingress SET status = 'FAILED', next_attempt_at = now() + interval '1 hour',"
        " received_at = now() - interval '2 hours'"
    )
    with connection.cursor() as cursor:  # como `crm_app`, sin tenant: cruza solo por la función
        cursor.execute(COUNTS, [now - 1])
        assert [c.name for c in cursor.description] == ["metric", "code", "total"]
        found = {(m, c): t for m, c, t in cursor.fetchall()}
    assert found == {
        ("ingress_failed", None): 1, ("ingress_dead", None): 1, ("ingress_lag_seconds", None): 0,
        ("token_invalid_count", None): 1, ("outbound_failed", "PROVIDER_ERROR"): 1,
    }  # fmt: skip
    for table in ("webhook_failures", "webhook_ingress"):
        with connection.cursor() as cursor, pytest.raises(DatabaseError, match="permission denied"):
            cursor.execute(f"SELECT count(*) FROM {table}")  # noqa: S608
        connection.close()
    with connection.cursor() as cursor:  # RLS: sin tenant, `crm_app` no ve ningún mensaje
        cursor.execute("SELECT count(*) FROM messages")
        assert cursor.fetchone() == (0,)
    for signature in ("meta_ingest_window_counts(bigint)",
                      "meta_ingest_counts(timestamptz, timestamptz)"):  # fmt: skip
        row = migrator.execute(
            "SELECT p.prosecdef, pg_get_userbyid(p.proowner), p.proconfig, p.provolatile,"
            " has_function_privilege('public', p.oid, 'EXECUTE'),"
            " has_function_privilege('crm_app', p.oid, 'EXECUTE')"
            " FROM pg_proc p WHERE p.oid = %s::regprocedure",
            [f"public.{signature}"],
        ).fetchone()
        assert row == (True, "crm_migrator", ["search_path=pg_catalog, public, pg_temp"], "s",
                       False, True), signature  # fmt: skip


def test_a_temp_table_cannot_shadow_the_counts(migrator: DB) -> None:
    now = bucket_now()
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE TEMP TABLE webhook_failures (created_at timestamptz, attempt integer)"
        )
        cursor.execute("INSERT INTO pg_temp.webhook_failures VALUES (%s, 8)", [at(now - 1)])
        cursor.execute(COUNTS, [now - 1])
        assert ("ingress_dead", None, 0) in cursor.fetchall()  # la fila falsa no cuenta
        cursor.execute(OLD_COUNTS, [at(now - 1, 0), at(now, 0)])
        assert ("ingress_dead", None, 0) in cursor.fetchall()  # tampoco por la anterior
    connection.close()


def test_the_task_is_scheduled_and_its_windows_outlive_the_purge(settings: Any) -> None:
    job = settings.CELERY_BEAT_SCHEDULE["conversations.meta_alerts"]
    assert job == {"task": tasks.meta_alerts.name, "schedule": 60.0, "options": {"expires": 60}}
    assert tasks.meta_alerts.tenancy == "platform"
    # Un contador (fechado al fin de su ventana) se lee hasta 2 ventanas y la gracia después, y
    # una reclamación vive 2 ventanas: la purga de los contadores de acceso (cada hora) solo borra
    # lo que lleva su calma sin tocarse.
    calm = max(window for _, window, *_ in settings.LOGIN_THROTTLE.values())
    assert 2 * W + ingest_alerts.GRACE <= calm
    assert set(settings.META_ALERTS) == ALL


def test_sentry_groups_the_same_alert_by_its_fingerprint() -> None:
    seen: dict[str, Any] = {}

    class Scope:
        def __enter__(self) -> Scope:
            return self

        def __exit__(self, *args: Any) -> None:
            seen["fingerprint"] = getattr(self, "fingerprint", None)

        def set_context(self, key: str, value: Any) -> None:
            seen["context"] = value

    sdk = SimpleNamespace(new_scope=Scope, capture_message=lambda m: seen.setdefault("message", m))
    sentry = object.__new__(reporting.SentryReporter)
    sentry._sdk = sdk  # type: ignore[assignment]
    sentry.capture_message("meta.alert.ingress_dead", {"count": 1}, fingerprint=["meta.alert.x"])
    assert seen == {"context": {"count": 1}, "message": "meta.alert.ingress_dead",
                    "fingerprint": ["meta.alert.x"]}  # fmt: skip


def test_a_sweep_that_breaks_midway_gives_its_window_back(
    migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = bucket_now()
    failures(migrator, now - 2, 8)
    real, calls = ingest_alerts._measure, []

    def once(*args: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("caída a medias")
        return real(*args)

    monkeypatch.setattr(ingest_alerts, "_measure", once)
    with pytest.raises(RuntimeError):
        sweep(monkeypatch, now)
    claims = "SELECT count(*) FROM login_throttles WHERE key LIKE 'mwh:alr:%%'"
    assert migrator.execute(claims).fetchone() == (0,)  # la reclamación se deshizo
    assert sweep(monkeypatch, now) == ["ingress_dead"]  # y la ventana se evalúa de nuevo


def test_the_current_window_trails_the_database_clock_by_the_grace() -> None:
    grace = ingest_alerts.GRACE
    assert ingest_alerts.window_of(10 * W + grace) == 10
    assert ingest_alerts.window_of(10 * W + grace - 0.001) == 9  # aún en gracia: no se cierra
    with connection.cursor() as cursor:
        cursor.execute("SELECT extract(epoch FROM now())")
        before = float(cursor.fetchone()[0])
    found = ingest_alerts._current()  # sin parchear: el reloj de la base
    assert found in (ingest_alerts.window_of(before), ingest_alerts.window_of(before + 1))


# ---- F7b-05g: el desfase de nuestro reloj respecto a la hora de Meta, en este proceso

T0 = dt.datetime(2026, 11, 18, 12, 0, tzinfo=dt.UTC)
SKEW = ingest_alerts.SKEW_EVENT


def skewed(monkeypatch: pytest.MonkeyPatch, behind: float) -> list[float]:
    """El reloj del proceso, `behind` segundos detrás del real, el estado del desfase a cero y el
    reloj monótono de los avisos en 1000 (la prueba lo mueve)."""
    real = timezone.now
    shift = dt.timedelta(seconds=behind)
    monkeypatch.setattr(ingest_alerts, "timezone", SimpleNamespace(now=lambda: real() - shift))
    monkeypatch.setattr(ingest_alerts, "_skew", deque(maxlen=ingest_alerts.SKEW_SAMPLES))
    monkeypatch.setattr(ingest_alerts, "_skew_alerted", None)
    mono = [1000.0]
    monkeypatch.setattr(ingest_alerts, "_now", lambda: mono[0])
    return mono


def ahead_by(monkeypatch: pytest.MonkeyPatch, *seconds: float | None) -> None:
    """Una muestra por valor: una hora de Meta esos segundos por delante de `T0` (nuestro reloj)."""
    monkeypatch.setattr(ingest_alerts, "timezone", SimpleNamespace(now=lambda: T0))
    for value in seconds:
        ingest_alerts.provider_time(None if value is None else T0 + dt.timedelta(seconds=value))


@pytest.fixture
def mono(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    return skewed(monkeypatch, 0)


def test_the_skew_figures_are_named_and_the_memory_is_bounded() -> None:
    assert (ingest_alerts.SKEW_AHEAD, ingest_alerts.SKEW_SAMPLES) == (30, 5)
    assert ingest_alerts.SKEW_QUIET == 300
    assert ingest_alerts._skew.maxlen == ingest_alerts.SKEW_SAMPLES


@pytest.mark.parametrize(
    ("samples", "fires"),
    [((31,) * 5, True), ((31,) * 4, False), ((30,) * 5, False), ((30.5,) * 5, True),
     ((31, 31, 10, 31, 31), False), ((10,) + (31,) * 5, True), ((31,) * 4 + (None,), False),
     ((31, 31, None, 31, 31, 31), True), ((-3600,) * 4 + (31,) * 5, True),
     ((31,) * 4 + (-5,), False)],
)  # fmt: skip
def test_only_samples_consistently_more_than_30_s_ahead_raise_the_alert(
    monkeypatch: pytest.MonkeyPatch, fresh: Spy, mono: list[float], samples: tuple[Any, ...],
    fires: bool,
) -> None:  # fmt: skip
    ahead_by(monkeypatch, *samples)
    assert [m for m, _, _ in fresh.messages] == ([SKEW] if fires else [])


def test_the_alert_carries_figures_only_and_waits_its_quiet_time(
    monkeypatch: pytest.MonkeyPatch, fresh: Spy, mono: list[float],
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG)
    ahead_by(monkeypatch, 95, 61.9, 70, 80, 90)
    assert fresh.messages == [
        (SKEW, {"ahead_seconds": 61, "samples": 5, "threshold": 30}, [SKEW])
    ]  # el menor de los cinco, en segundos enteros; ni ids ni texto
    record = next(r for r in caplog.records if SKEW in str(r.msg))
    assert record.levelno == logging.ERROR
    assert '"ahead_seconds": 61, "samples": 5, "threshold": 30' in json_formatter().format(record)
    mono[0] += ingest_alerts.SKEW_QUIET - 1
    ahead_by(monkeypatch, 95)
    assert len(fresh.messages) == 1  # dentro de la calma: no repite
    mono[0] += 1
    ahead_by(monkeypatch, 95)
    assert len(fresh.messages) == 2  # pasada la calma, y aún desfasado: avisa otra vez


def test_a_broken_reporter_never_breaks_the_ingest(
    monkeypatch: pytest.MonkeyPatch, mono: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> Any:
        raise RuntimeError("sin sentry")

    monkeypatch.setattr(reporting, "reporter", broken)
    caplog.set_level(logging.WARNING)
    ahead_by(monkeypatch, *(40,) * 5)
    assert "meta.alert.report_failed" in caplog.text


def test_a_broken_logger_never_breaks_the_ingest(
    monkeypatch: pytest.MonkeyPatch, fresh: Spy, mono: list[float]
) -> None:
    """Revisión de #958: el registro del aviso también va dentro del `try`; si falla, la muestra
    que lo disparó no tumba el mensaje."""

    class Broken:
        def error(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("sin registro")

        def warning(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("sin registro")

    monkeypatch.setattr(ingest_alerts, "logger", Broken())
    ahead_by(monkeypatch, *(40,) * 5)  # no lanza


def test_threads_at_once_keep_five_samples_and_raise_one_alert(
    monkeypatch: pytest.MonkeyPatch, fresh: Spy, mono: list[float]
) -> None:
    """Hilos a la vez, cambiando de hilo tan a menudo como se puede: la cola sigue con 5 muestras y
    sale un solo aviso (sin el candado, dos hilos podrían pasar la comprobación a la vez)."""
    monkeypatch.setattr(ingest_alerts, "timezone", SimpleNamespace(now=lambda: T0))
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    start = threading.Barrier(8)

    def work() -> None:
        start.wait(timeout=10)
        for _ in range(300):
            ingest_alerts.provider_time(T0 + dt.timedelta(seconds=45))

    threads = [threading.Thread(target=work) for _ in range(8)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
    finally:
        sys.setswitchinterval(interval)
    assert len(ingest_alerts._skew) == 5 and len(fresh.messages) == 1


def test_a_forked_worker_starts_with_its_own_empty_skew(
    monkeypatch: pytest.MonkeyPatch, mono: list[float]
) -> None:
    """Celery prefork: el hijo no hereda las muestras, el aviso ni un candado tomado."""
    ahead_by(monkeypatch, *(45,) * 5)
    assert ingest_alerts._skew_alerted is not None
    ingest_alerts._skew_lock.acquire()  # como si otro hilo lo tuviera al bifurcar
    try:
        pid = os.fork()
        if pid == 0:  # el hijo: sale sin volver a pytest
            fresh = len(ingest_alerts._skew) == 0 and ingest_alerts._skew_alerted is None
            os._exit(0 if fresh and ingest_alerts._skew_lock.acquire(timeout=1) else 1)
        _, status = os.waitpid(pid, 0)
    finally:
        ingest_alerts._skew_lock.release()
    assert os.waitstatus_to_exitcode(status) == 0
