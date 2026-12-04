"""F11-05a (#1180; ADR-049): el barrido en `SIMULATE` con PostgreSQL, `crm_app`, hilos y
conexiones reales; el reloj de la pasada se mueve (`sweep.clock`). Datos ficticios."""

import datetime as dt
import threading
from collections import Counter
from importlib import import_module
from itertools import count
from types import SimpleNamespace
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
import pytest
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.automations import sweep, tasks
from apps.automations.params import defaults
from apps.contacts.models import Contact
from apps.conversations import commands, delivery
from apps.conversations.models import ChannelAccount, Conversation
from apps.tasks.automation import cancel_automation_task, create_automation_task
from apps.tasks.commands import BadReference
from apps.tasks.models import Task
from core.tenancy.context import TenantContext
from core.tenancy.scope import tenant_scope
from tests.factories import make_user
from tests.logs import log_text
from tests.test_authorization import give
from tests.test_contacts_api import crm
from tests.test_conversation_commands import inbound, outbound, run
from tests.test_conversations_awaiting_reply import app_conninfo, move, since, status
from tests.test_memberships import ctx, join

__all__ = ["crm"]
pytestmark = pytest.mark.usefixtures("tenant_db")
type DB = psycopg.Connection[Any]
type NS = SimpleNamespace
type MP = pytest.MonkeyPatch
type LOGS = pytest.LogCaptureFixture
BASE = dt.datetime(2030, 1, 7, 17, 0, tzinfo=dt.UTC)  # lunes, 12:00 en Lima
SECRET = "Mi DNI es 12345678"  # noqa: S105 — texto de prueba: nunca en ejecuciones ni logs
STATE = (  # mensajes, eventos (`message.*` o cualquiera), conversaciones, cotizaciones, ventas
    "SELECT (SELECT count(*) FROM messages), (SELECT count(*) FROM outbox_events), (SELECT"
    " array_agg((status, version, updated_at, awaiting_reply_since)::text) FROM conversations),"
    " (SELECT array_agg((status, version)::text) FROM quotes),"
    " (SELECT array_agg((stage_id, version)::text) FROM opportunities)"
)
_numbers = count(1)
OPEN_UQ = import_module("apps.automations.migrations.0002_automation_runs_open_uq")
RETRY_IDX = import_module("apps.automations.migrations.0003_automation_runs_retry_idx")


def rule(migrator: DB, org: UUID) -> UUID:
    found = migrator.execute(
        "INSERT INTO automation_rules (organization_id, key, mode, params, version,"
        " simulate_since) VALUES (%s, %s, 'SIMULATE', '{}', 1, now()) RETURNING id",
        [org, sweep.KEY],
    ).fetchone()
    return found[0]  # type: ignore[index,no-any-return]


def events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [r.msg for r in caplog.records if isinstance(r.msg, dict) and r.msg["event"] == name]


@pytest.fixture(autouse=True)
def step_one_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """F11-06: estas pruebas son del paso 1; el paso 2, en `test_automations_escalation.py`."""
    monkeypatch.setattr(sweep, "ESCALATIONS", "SELECT NULL, NULL WHERE false")


@pytest.fixture
def w(crm: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """`crm` (ana Owner, vera Vendedora y sam Supervisor, en «ventas»), cuentas y la regla en A."""
    accounts = {}
    for org in (crm.a, crm.b):
        with tenant_scope(ctx(org)):
            accounts[org] = ChannelAccount.objects.create(
                platform="SANDBOX", name="Sandbox", external_account_id=f"s-{org}"
            )
    clock = [BASE]
    monkeypatch.setattr(sweep, "clock", lambda _: clock[0])
    team = migrator.execute("SELECT id FROM teams WHERE slug = 'ventas'").fetchone()[0]  # type: ignore[index]
    return SimpleNamespace(
        **vars(crm), accounts=accounts, account_a=accounts[crm.a], clock=clock, team=team,
        contact_a=SimpleNamespace(pk=crm.ids["plain"]), rule=rule(migrator, crm.a),
    )  # fmt: skip


def waiting(w: SimpleNamespace, org: UUID | None = None, **over: Any) -> UUID:
    org = org or w.a
    with tenant_scope(ctx(org)):
        contact = Contact.objects.create(display_name="Cliente ficticio")
        made = Conversation.objects.create(
            number=f"CONV-{next(_numbers):05d}", contact_id=contact.pk,
            channel_account_id=w.accounts[org].pk, last_message_at=timezone.now(),
            last_message_direction="INBOUND", last_message_preview=SECRET[:20], **over,
        )  # fmt: skip
    return made.pk  # type: ignore[no-any-return]


def tick(w: SimpleNamespace, org: UUID | None = None, **step: int) -> Counter[str]:
    w.clock[0] += dt.timedelta(**(step or {"days": 7}))  # por omisión, el lunes siguiente
    return sweep.evaluate(TenantContext(org or w.a, "celery"))


def answer(w: NS, convo: UUID) -> None:
    with tenant_scope(ctx(w.a)):
        Conversation.objects.filter(pk=convo).update(last_message_direction="OUTBOUND")


def runs(migrator: DB) -> list[tuple[Any, ...]]:
    sql = "SELECT subject_id, episode_at, mode, status, reason, recipients, attempts, task_ids"
    return migrator.execute(sql + " FROM automation_runs ORDER BY created_at, id").fetchall()


def test_switched_off_the_beat_and_the_task_touch_no_database(w: NS, monkeypatch: MP) -> None:
    monkeypatch.setattr(settings, "AUTOMATIONS_ENABLED", False)
    with CaptureQueriesContext(connection) as queries:  # los cuerpos: ninguna consulta
        assert tasks.sweep.run.__wrapped__() == {"organizations": 0, "enqueued": 0, "failed": 0}
        assert tasks.evaluate.run.__wrapped__(str(w.a)) == {}
    assert len(queries.captured_queries) == 0
    with CaptureQueriesContext(connection) as queries:  # como tarea: solo la guarda de tenancy
        tasks.sweep()
        tasks.evaluate(str(w.a))
    assert [q["sql"].startswith("SELECT current_setting(") for q in queries] == [True, True]
    monkeypatch.setattr(settings, "AUTOMATIONS_ENABLED", True)
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(tasks.evaluate, "apply_async", lambda **kw: sent.append(kw))
    assert tasks.sweep()["enqueued"] == 2
    assert sorted(kw["kwargs"]["organization_id"] for kw in sent) == sorted([str(w.a), str(w.b)])
    assert {kw["expires"] for kw in sent} == {60}
    assert settings.CELERY_BEAT_SCHEDULE["automations.sweep"] == {
        "task": "automations.sweep", "schedule": 60.0, "options": {"expires": 60},
    }  # fmt: skip


def test_simulate_writes_a_run_and_no_task_message_or_state(
    w: NS, migrator: DB, caplog: LOGS
) -> None:
    mine = waiting(w, assigned_user_id=w.vera.pk)
    before = migrator.execute(STATE).fetchone()
    assert tick(w) == Counter(simulated=1)
    [(subject, episode, mode, state, reason, who, attempts, made)] = runs(migrator)
    assert (subject, mode, state, reason, who, attempts, made) == (
        mine, "SIMULATE", "DONE", None, [w.vera.pk], 0, [],
    )  # fmt: skip
    assert episode == since(migrator, SimpleNamespace(pk=mine))
    assert tick(w) == Counter() and len(runs(migrator)) == 1  # repetir no crea otra
    assert migrator.execute(STATE).fetchone() == before  # ni mensajes, ni eventos, ni estados
    assert migrator.execute("SELECT count(*) FROM tasks").fetchone() == (0,)
    seen = log_text(caplog) + str(runs(migrator))
    assert SECRET[:8] not in seen and str(mine) not in log_text(caplog)


def test_paused_or_off_write_nothing_and_a_pause_stops_the_pass(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    waiting(w, assigned_user_id=w.vera.pk)
    migrator.execute(
        "INSERT INTO automation_switches (organization_id, paused, changed_at)"
        " VALUES (%s, true, now())", [w.a],
    )  # fmt: skip
    assert tick(w) == Counter()
    migrator.execute("UPDATE automation_switches SET paused = false")
    monkeypatch.setattr(settings, "AUTOMATIONS_ENABLED", False)
    assert tick(w) == Counter()
    monkeypatch.setattr(settings, "AUTOMATIONS_ENABLED", True)
    migrator.execute("UPDATE automation_rules SET mode = 'OFF', simulate_since = NULL")
    assert tick(w) == Counter() and runs(migrator) == []  # `OFF` sin ejecuciones abiertas
    migrator.execute("UPDATE automation_rules SET mode = 'SIMULATE', simulate_since = now()")
    waiting(w, assigned_user_id=w.vera.pk)
    real = sweep.recipients  # pausar a mitad de pasada: se detiene en el siguiente sujeto

    def pause_after(*args: Any) -> list[UUID]:
        migrator.execute("UPDATE automation_switches SET paused = true")  # otra conexión
        return real(*args)

    monkeypatch.setattr(sweep, "recipients", pause_after)
    assert tick(w) == Counter(simulated=1, stopped=1)
    assert len(runs(migrator)) == 1


@pytest.mark.parametrize(("utc", "zone", "inside"), [
    ("2030-01-07T14:00", "America/Lima", True),  # lunes 09:00: abre
    ("2030-01-12T23:59", "America/Lima", True),  # sábado 18:59
    ("2030-01-13T00:00", "America/Lima", False),  # sábado 19:00: cierra
    ("2030-01-13T17:00", "America/Lima", False),  # domingo
    ("2030-03-09T14:30", "America/New_York", True),  # sábado 09:30 EST
    ("2030-03-11T13:30", "America/New_York", True),  # lunes 09:30 EDT: la misma hora UTC
    ("2030-11-02T22:30", "America/New_York", True),  # sábado 18:30 EDT
    ("2030-11-04T23:30", "America/New_York", True),  # lunes 18:30 EST
    ("2030-11-01T23:30", "America/New_York", False),  # viernes 19:30 EDT
    ("2030-01-07T17:00", None, False),  # sin zona (no abre, F11-11): fuera de horario
])  # fmt: skip
def test_working_hours_follow_the_zone_and_its_dst(
    utc: str, zone: str | None, inside: bool
) -> None:
    now = dt.datetime.fromisoformat(utc).replace(tzinfo=dt.UTC)
    assert sweep.in_hours(now, ZoneInfo(zone) if zone else None, defaults(sweep.KEY)) is inside


def fails_once(monkeypatch: MP, subject: UUID) -> None:
    """La próxima búsqueda de destinatarios de `subject` falla: su ejecución queda en `FAILED`."""
    real = sweep.recipients

    def flaky(tenant: TenantContext, conversation: Conversation, *args: Any) -> list[UUID]:
        if conversation.pk == subject:
            monkeypatch.setattr(sweep, "recipients", real)
            raise RuntimeError(SECRET)
        return real(tenant, conversation, *args)

    monkeypatch.setattr(sweep, "recipients", flaky)


def test_outside_hours_nothing_new_but_an_answered_one_still_closes(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    first, failed = (waiting(w, assigned_user_id=w.vera.pk) for _ in range(2))
    fails_once(monkeypatch, failed)
    assert tick(w) == Counter(simulated=1, failed=1)
    answer(w, first)
    waiting(w, assigned_user_id=w.vera.pk)
    assert tick(w, days=6) == Counter(closed=1)  # domingo: ni avisos nuevos ni reintentos (M9)
    assert sorted(r[3] for r in runs(migrator)) == ["CLOSED", "FAILED"]
    assert tick(w, days=1) == Counter(simulated=2)  # lunes: reintenta y avisa


def test_recipients_chain_only_picks_who_sees_it(w: NS, migrator: DB) -> None:
    other = make_user(email="otra@example.com")
    give(w.a, join(w.a, other).pk, {"conversations.view": "OWN"})
    give(w.a, w.m["vera"], {"conversations.assign": None})  # vendedora OWN que puede asignar

    def chosen(convo: UUID, limit: int = 3) -> list[UUID]:
        with tenant_scope(ctx(w.a)) as system:
            return sweep.recipients(system, Conversation.objects.get(pk=convo), limit)

    hers = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    assert chosen(hers) == [w.vera.pk]
    migrator.execute("UPDATE organization_memberships SET status = 'SUSPENDED' WHERE id = %s",
                     [w.m["vera"]])  # fmt: skip
    assigners = sorted([w.ana.pk, w.sam.pk])  # vera, suspendida, ya no; sam ve las del equipo
    assert chosen(hers) == assigners and chosen(hers, 1) == assigners[:1]
    migrator.execute("UPDATE team_members SET team_role = 'SUPERVISOR' WHERE membership_id = %s",
                     [w.m["sam"]])  # fmt: skip
    assert chosen(hers) == [w.sam.pk]  # el supervisor del equipo, antes que los que asignan
    migrator.execute("UPDATE team_members SET is_active = false WHERE membership_id = %s",
                     [w.m["sam"]])  # fmt: skip
    assert chosen(hers) == assigners  # un supervisor inactivo en el equipo, no
    migrator.execute("UPDATE team_members SET is_active = true")
    migrator.execute("UPDATE organization_memberships SET status = 'ACTIVE'")
    theirs = waiting(w, assigned_user_id=other.pk)
    migrator.execute("UPDATE users SET is_active = false WHERE id = %s", [other.pk])
    assert chosen(theirs) == [w.ana.pk]  # ni vera (OWN, no es suya) ni sam (no es del equipo)
    migrator.execute("UPDATE users SET is_active = true WHERE id = %s", [other.pk])
    assert chosen(theirs) == [other.pk]


def test_caps_skip_and_retries_never_starve_new_conversations_or_closings(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    monkeypatch.setattr(sweep, "MAX_PER_PASS", 2)
    migrator.execute("UPDATE automation_rules SET params = '{\"max_open_per_user\": 1}'")
    v1, v2, v3 = (waiting(w, assigned_user_id=w.vera.pk) for _ in range(3))
    anas = waiting(w, assigned_user_id=w.ana.pk)
    assert tick(w) == Counter(simulated=1, capped=1, capped_pass=1)
    assert tick(w) == Counter(capped=2, capped_pass=1)
    assert tick(w) == Counter(capped=1, simulated=1)  # los reintentos dejan sitio a las nuevas
    answer(w, anas)  # su ejecución tiene un id posterior a los reintentos: se cierra igual
    assert tick(w) == Counter(closed=1, capped=1)
    answer(w, v1)
    assert tick(w) == Counter(closed=1, simulated=1)  # libera el tope; reintenta la más antigua
    assert {r[0]: r[3:5] for r in runs(migrator)} == {
        v1: ("CLOSED", "RESOLVED"), v2: ("DONE", None), v3: ("SKIPPED", "CAPPED"),
        anas: ("CLOSED", "RESOLVED")}  # fmt: skip


def test_the_pass_cap_and_three_capped_passes_log_a_storm(
    w: NS, migrator: DB, monkeypatch: MP, caplog: LOGS
) -> None:
    monkeypatch.setattr(sweep, "MAX_PER_PASS", 1)
    subjects = [waiting(w, assigned_user_id=w.vera.pk) for _ in range(5)]
    assert tick(w) == Counter(simulated=1, capped_pass=1)
    assert tick(w) == tick(w) == Counter(simulated=1, capped_pass=1)
    storms = events(caplog, "automations.storm")
    assert len(storms) == 1 and storms[0]["runs"] == 3 and storms[0]["rule"] == sweep.KEY
    assert all(str(s) not in log_text(caplog) for s in subjects)
    assert [r[3] for r in runs(migrator)] == ["DONE"] * 3  # la regla sigue: nadie la apaga sola
    assert migrator.execute("SELECT mode FROM automation_rules").fetchone() == ("SIMULATE",)


class Locked(Exception):  # noqa: N818 — como un `lock_timeout` de PostgreSQL
    sqlstate = "55P03"


def test_a_failure_retries_with_backoff_and_dies_at_the_third(
    w: NS, migrator: DB, monkeypatch: MP, caplog: LOGS
) -> None:
    mine = waiting(w, assigned_user_id=w.vera.pk)
    errors: list[Exception] = [Locked(), RuntimeError(SECRET), RuntimeError(SECRET)]

    def broken(*args: Any) -> list[UUID]:
        raise errors.pop(0)

    monkeypatch.setattr(sweep, "recipients", broken)
    assert tick(w) == Counter(failed=1)
    assert [r[3:5] + (r[6],) for r in runs(migrator)] == [("FAILED", "LOCK_TIMEOUT", 1)]
    assert tick(w, minutes=1) == Counter()  # 2^1 minutos
    assert tick(w, minutes=1) == Counter(failed=1)
    assert tick(w, minutes=3) == Counter()  # 2^2 minutos
    assert tick(w, minutes=1) == Counter(dead=1)
    assert [r[3:5] + (r[6],) for r in runs(migrator)] == [("DEAD", "DB_ERROR", 3)]
    assert tick(w) == Counter()  # `DEAD`: no se reintenta ni abre otra
    dead = events(caplog, "automations.run_dead")
    assert len(dead) == 1 and (dead[0]["rule"], dead[0]["reason"]) == (sweep.KEY, "DB_ERROR")
    assert set(dead[0]) <= {"event", "level", "timestamp", "logger", "organization_id", "rule",
                            "reason", "correlation_id", "request_id"}  # solo códigos  # fmt: skip
    assert SECRET[:8] not in log_text(caplog) and str(mine) not in log_text(caplog)
    answer(w, mine)
    assert tick(w) == Counter(closed=1)


def as_app(org: UUID) -> DB:
    app = psycopg.connect(app_conninfo())  # `crm_app`, con el tenant en su transacción
    app.execute("SELECT set_config('app.tenant_id', %s, true)", [str(org)])
    return app


def test_two_claims_at_once_wait_on_either_unique_key(w: NS, migrator: DB) -> None:
    claim = ("INSERT INTO automation_runs (organization_id, rule_id, rule_version, rule_key,"
             " subject_type, subject_id, episode_at, step, mode, status) VALUES (%s, %s, 1, %s,"
             " 'conversation', %s, %s, 1, 'SIMULATE', 'DONE') ON CONFLICT DO NOTHING"
             " RETURNING id")  # fmt: skip
    index = migrator.execute(OPEN_UQ.STATE, [OPEN_UQ.INDEX]).fetchone()
    assert index == (True, OPEN_UQ.DEFINITION)  # único y parcial, como lo crea la migración
    retry = migrator.execute(RETRY_IDX.STATE, [RETRY_IDX.INDEX]).fetchone()
    assert retry == (True, RETRY_IDX.DEFINITION)  # F11-05b: el de los reintentos
    later = BASE + dt.timedelta(days=1)  # otra hora: solo choca con `automation_runs_open_uq`
    for outcome, second_episode, inserted in (("rollback", BASE, True), ("commit", BASE, False),
                                              ("commit", later, False)):  # fmt: skip
        args = [w.a, w.rule, sweep.KEY, waiting(w)]
        first, second, got = as_app(w.a), as_app(w.a), list[Any]()
        assert first.execute(claim, [*args, BASE]).fetchone() is not None
        waiter = threading.Thread(
            target=lambda c=second, a=[*args, second_episode], out=got: out.append(
                c.execute(claim, a).fetchone()
            )
        )
        waiter.start()
        waiter.join(timeout=1)
        assert waiter.is_alive()  # espera a la transacción de la otra, no falla
        getattr(first, outcome)()
        waiter.join(timeout=10)
        second.commit()
        first.close()
        second.close()
        assert (got[0] is not None) is inserted, (outcome, second_episode)


def test_two_sweeps_at_once_leave_one_run_per_conversation(w: NS, migrator: DB) -> None:
    subjects = {waiting(w, assigned_user_id=w.vera.pk) for _ in range(3)}
    w.clock[0] += dt.timedelta(days=7)
    start, results = threading.Barrier(2), list[Any]([None, None])

    def evaluate(index: int) -> None:
        try:
            start.wait(timeout=10)
            results[index] = sweep.evaluate(TenantContext(w.a, "celery"))
        finally:
            connection.close()

    threads = [threading.Thread(target=evaluate, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(r[0] for r in runs(migrator)) == sorted(subjects)
    assert sum(r["simulated"] for r in results) == 3


@pytest.mark.parametrize("mode", ["SIMULATE", "ON"])
def test_cases_a_and_b_open_no_second_run_or_task(w: NS, migrator: DB, mode: str) -> None:
    migrator.execute("UPDATE automation_rules SET mode = %s, simulate_since = CASE WHEN %s ="
                     " 'ON' THEN NULL ELSE now() END", [mode, mode])  # fmt: skip
    made = Counter({{"SIMULATE": "simulated", "ON": "created"}[mode]: 1})
    first, _ = inbound(w, "wamid.a1")  # a) resuelta sin responder, vuelve a escribir, falla
    convo = SimpleNamespace(pk=first.conversation_id)
    status(w, convo, "RESOLVED", resolved_at=timezone.now())
    inbound(w, "wamid.a2")
    assert tick(w) == made
    reply, _ = outbound(w, convo)
    move(w, reply, "FAILED", "PROVIDER_REJECTED")
    assert since(migrator, convo) == first.created_at  # volvió a antes de la resolución
    assert tick(w) == Counter() and len(runs(migrator)) == 1
    status(w, convo, "CLOSED", closed_at=timezone.now())
    assert tick(w) == Counter(closed=1)
    m1, _ = inbound(w, "wamid.b1")  # b) M1, respuesta en cola, M2, falla, falla otra
    other = SimpleNamespace(pk=m1.conversation_id)
    queued, _ = outbound(w, other)
    m2, _ = inbound(w, "wamid.b2")
    move(w, queued, "FAILED", "PROVIDER_REJECTED")
    assert tick(w) == made
    again, _ = outbound(w, other)
    move(w, again, "FAILED", "PROVIDER_REJECTED")
    assert since(migrator, other) == m1.created_at < m2.created_at  # M2 y luego M1
    assert tick(w) == Counter()
    assert [(r[0], r[1], r[3]) for r in runs(migrator)][1:] == [(other.pk, m2.created_at, "DONE")]
    found = migrator.execute("SELECT status, count(*) FROM tasks GROUP BY 1 ORDER BY 1").fetchall()
    assert found == ([] if mode == "SIMULATE" else [("CANCELLED", 2), ("PENDING", 2)])  # ana, sam


def test_one_run_per_episode_and_an_hour_back_counts_from_closing(w: NS, migrator: DB) -> None:
    first, _ = inbound(w, "wamid.1")
    convo = SimpleNamespace(pk=first.conversation_id)
    assert tick(w) == Counter(simulated=1)
    for n in range(2, 4):  # resolver y volver a escribir: un episodio nuevo cada vez
        status(w, convo, "RESOLVED", resolved_at=timezone.now())
        assert tick(w) == Counter(closed=1) and tick(w) == Counter()
        inbound(w, f"wamid.{n}")
        assert tick(w) == Counter(simulated=1) and tick(w) == Counter()
    status(w, convo, "RESOLVED", resolved_at=timezone.now())
    assert tick(w) == Counter(closed=1)
    closed_at = w.clock[0]
    inbound(w, "wamid.4")  # la reabre y la respuesta falla antes de la pasada (caso a)
    reply, _ = outbound(w, convo)
    move(w, reply, "FAILED", "PROVIDER_REJECTED")
    assert since(migrator, convo) == first.created_at  # la hora de un episodio ya cerrado
    assert tick(w, minutes=5) == Counter()  # 15 minutos desde el cierre, no desde esa hora
    assert tick(w) == Counter(simulated=1) and tick(w) == tick(w) == Counter()
    found = runs(migrator)
    assert [r[3] for r in found] == ["CLOSED"] * 3 + ["DONE"] and len({r[1] for r in found}) == 4
    assert found[-1][1] == closed_at


def test_each_subject_reads_its_row_again_before_claiming_or_closing(w: NS, migrator: DB) -> None:
    fresh = waiting(w, assigned_user_id=w.vera.pk)  # espera desde ahora, no desde hace 15 min
    now = migrator.execute("SELECT now()").fetchone()[0]  # type: ignore[index]
    run_ = sweep.Pass(TenantContext(w.a, "celery"), w.rule, "SIMULATE", 1, defaults(sweep.KEY), now)
    with sweep._pass_lock(run_.ctx):  # como en una pasada
        assert sweep.claim(run_, fresh, None, Counter()) == "skipped"
    old = waiting(w, assigned_user_id=w.vera.pk)
    assert tick(w) == Counter(simulated=2)
    [(run_id,)] = migrator.execute(
        "SELECT id FROM automation_runs WHERE subject_id = %s", [old]
    ).fetchall()
    later = sweep.Pass(run_.ctx, w.rule, "SIMULATE", 1, run_.params, w.clock[0])
    with sweep._pass_lock(run_.ctx):
        assert sweep.close(run_, old, run_id, Counter()) == "skipped"  # el cliente sigue esperando
        assert sweep.claim(later, old, None, Counter()) == "skipped"  # ya la tiene: ON CONFLICT
    assert [r[3] for r in runs(migrator)] == ["DONE", "DONE"]


def test_echo_or_standby_keep_the_wait_an_opt_out_reply_ends_it(w: NS, migrator: DB) -> None:
    first, _ = inbound(w, "wamid.1")
    convo = first.conversation_id
    assert tick(w) == Counter(simulated=1)
    with tenant_scope(ctx(w.a)) as system:  # otra app o la bandeja nativa: no se registra
        assert delivery.social(system, w.account_a, {"message": {"mid": "m.1", "app_id": "77"}})
    inbound(w, "wamid.2", standby=True)
    assert tick(w) == Counter() and [r[3] for r in runs(migrator)] == ["DONE"]
    run(w, commands.queue_confirmation, conversation_id=convo, body="Listo")  # del sistema
    assert tick(w) == Counter(closed=1)


def test_each_organization_only_sees_and_writes_its_own(w: NS, migrator: DB) -> None:
    rule(migrator, w.b)
    give(w.b, w.m_luis, {"conversations.view": "ORGANIZATION"})
    theirs, mine = waiting(w, org=w.b), waiting(w, assigned_user_id=w.vera.pk)
    assert tick(w) == Counter(simulated=1)
    assert [r[0] for r in runs(migrator)] == [mine]
    assert tick(w, org=w.b) == Counter(no_recipient=1)  # luis ve, pero nadie asigna en B
    give(w.b, w.m_luis, {"conversations.assign": None})
    assert tick(w, org=w.b) == Counter(simulated=1)
    [(subject, who)] = migrator.execute(
        "SELECT subject_id, recipients FROM automation_runs WHERE organization_id = %s", [w.b]
    ).fetchall()
    assert (subject, who) == (theirs, [w.luis.pk])  # RLS de la tabla: test_automations_foundation


# F11-05b (#1216): el camino `ON`, las tareas y su cierre.
ON = "UPDATE automation_rules SET mode = 'ON', simulate_since = NULL"
TASKS = "SELECT id, assigned_user_id, status, version, cancel_reason, conversation_id FROM tasks"
LIMA = "La conversación ya se respondió o se cerró"


def tasks_(migrator: DB) -> list[tuple[Any, ...]]:
    return migrator.execute(TASKS + " ORDER BY created_at, id").fetchall()


def more_assigners(w: NS, n_more: int = 2) -> None:
    """Miembros que ven y asignan todas: con ana y sam, cuatro posibles destinatarios."""
    for n in range(n_more):
        user = make_user(email=f"asigna{n}@example.com")
        give(w.a, join(w.a, user).pk, {"conversations.view": "ORGANIZATION",
                                       "conversations.assign": None})  # fmt: skip


def test_on_creates_one_task_per_recipient_once_and_nothing_else(
    w: NS, migrator: DB, monkeypatch: MP, caplog: LOGS
) -> None:
    more_assigners(w)
    convo = waiting(w)
    assert tick(w) == Counter(simulated=1)  # `SIMULATE`: sin tareas
    skipped = waiting(w)
    migrator.execute(  # una `SKIPPED` de `SIMULATE` nunca se reintenta en `ON`
        "INSERT INTO automation_runs (organization_id, rule_id, rule_version, rule_key,"
        " subject_type, subject_id, episode_at, step, mode, status, reason) SELECT %s, %s, 1, %s,"
        " 'conversation', %s, awaiting_reply_since, 1, 'SIMULATE', 'SKIPPED', 'CAPPED'"
        " FROM conversations"
        " WHERE id = %s", [w.a, w.rule, sweep.KEY, skipped, skipped],
    )  # fmt: skip
    assert tasks_(migrator) == []
    before = migrator.execute(STATE).fetchone()
    migrator.execute(ON)
    monkeypatch.setattr(sweep, "MANY_OPEN", 2)
    assert tick(w) == Counter(created=2)  # el modo está en la clave: una real, una vez
    due = w.clock[0]  # `due_at = now`: vencida ya
    assert tick(w) == tick(w) == Counter()
    assert migrator.execute(STATE).fetchone() == before  # ni mensajes, ni eventos, ni estados
    made = tasks_(migrator)
    found = migrator.execute(
        "SELECT subject_id, status, recipients, task_ids FROM automation_runs WHERE mode = 'ON'"
        " AND subject_id = %s", [convo],
    ).fetchall()  # fmt: skip
    [(_, state, who, ids)] = found
    assert state == "DONE" and len(who) == 3
    assert sorted(ids) == sorted(t[0] for t in made if t[5] == convo)
    assert sorted(t[1] for t in made if t[0] in ids) == sorted(who)  # como mucho 3 (D-F11-04)
    assert {t[2:5] for t in made} == {("PENDING", 1, None)} and len(made) == 6
    row = migrator.execute(
        "SELECT type, priority, source, due_at, created_by_user_id, conversation_id FROM tasks"
        " WHERE id = %s", [ids[0]],
    ).fetchone()  # fmt: skip
    assert row == ("MESSAGE", "HIGH", "AUTOMATION", due, None, convo)
    audit = migrator.execute(
        "SELECT actor_type, actor_id, metadata ->> 'run_id' FROM audit_logs WHERE action ="
        " 'task.created' AND entity_id = %s", [ids[0]],
    ).fetchall()  # fmt: skip
    run_id = migrator.execute("SELECT id FROM automation_runs WHERE task_ids @> %s", [[ids[0]]])
    assert audit == [("SYSTEM", None, str(run_id.fetchone()[0]))]  # type: ignore[index]
    assert migrator.execute(
        "SELECT status, attempts FROM automation_runs WHERE mode = 'SIMULATE' AND subject_id = %s",
        [skipped],
    ).fetchone() == ("SKIPPED", 0)  # fmt: skip
    assert len(events(caplog, "automations.many_open_runs")) == 2  # con 4 abiertas, no con 2


def test_closing_cancels_only_open_unchanged_tasks_also_after_on_to_simulate(
    w: NS, migrator: DB
) -> None:
    more_assigners(w)
    migrator.execute(ON)
    convo = waiting(w)
    assert tick(w) == Counter(created=1)
    changed, gone, kept = (t[0] for t in tasks_(migrator))
    migrator.execute("UPDATE tasks SET version = 2, priority = 'LOW' WHERE id = %s", [changed])
    migrator.execute("UPDATE tasks SET deleted_at = now() WHERE id = %s", [gone])
    migrator.execute("UPDATE automation_rules SET mode = 'SIMULATE', simulate_since = now()")
    answer(w, convo)
    assert tick(w) == Counter(closed=1)  # el cierre de una de `ON`, en una pasada de `SIMULATE`
    assert [r[3:5] for r in runs(migrator)] == [("CLOSED", "RESOLVED")]
    assert [t[2:5] for t in tasks_(migrator)] == [
        ("PENDING", 2, None), ("PENDING", 1, None), ("CANCELLED", 2, LIMA),
    ]  # fmt: skip
    audit = migrator.execute(
        "SELECT entity_id, metadata ->> 'reason' FROM audit_logs WHERE action = 'task.cancelled'"
    ).fetchall()
    assert audit == [(kept, "RESOLVED")]


def test_a_rule_set_off_retires_its_open_runs_and_cancels_their_tasks(w: NS, migrator: DB) -> None:
    convo = waiting(w, assigned_user_id=w.vera.pk)
    assert tick(w) == Counter(simulated=1)
    migrator.execute(ON)
    assert tick(w) == Counter(created=1)
    migrator.execute("UPDATE automation_rules SET mode = 'OFF'")
    migrator.execute(
        "INSERT INTO automation_switches (organization_id, paused, changed_at)"
        " VALUES (%s, true, now())", [w.a],
    )  # fmt: skip
    assert tick(w) == Counter()  # pausada: ni retira
    migrator.execute("UPDATE automation_switches SET paused = false")
    assert tick(w, minutes=1) == Counter(retired=2)  # a cualquier hora y de los dos modos
    closed_at = w.clock[0]
    assert [r[3:5] for r in runs(migrator)] == [("CLOSED", "RULE_CHANGED")] * 2
    assert [t[2:5] for t in tasks_(migrator)] == [("CANCELLED", 2, "La automatización cambió")]
    assert tick(w) == Counter()
    migrator.execute("UPDATE automation_rules SET mode = 'SIMULATE', simulate_since = now()")
    assert tick(w) == Counter(simulated=1)  # otra ejecución, contada desde el cierre
    assert runs(migrator)[-1][:2] == (convo, closed_at)


def test_on_caps_open_tasks_per_person_not_open_runs(w: NS, migrator: DB) -> None:
    migrator.execute(ON + ", params = '{\"max_open_per_user\": 1}'")
    first, second = (waiting(w, assigned_user_id=w.vera.pk) for _ in range(2))
    assert tick(w) == Counter(created=1, capped=1)
    assert tick(w) == Counter(capped=1)
    migrator.execute("UPDATE tasks SET status = 'DONE', completed_at = now(), version = 2")
    assert tick(w) == Counter(created=1)  # su tarea está hecha; la conversación sigue esperando
    assert [r[3] for r in runs(migrator)] == ["DONE", "DONE"]
    assert [t[1:3] for t in tasks_(migrator)] == [(w.vera.pk, "DONE"), (w.vera.pk, "PENDING")]
    assert {r[0] for r in runs(migrator)} == {first, second}
    migrator.execute("UPDATE tasks SET version = 2 WHERE status = 'PENDING'")  # la cambió ella
    answer(w, second)
    third = waiting(w, assigned_user_id=w.vera.pk)
    assert tick(w) == Counter(closed=1, capped=1)  # su tarea sigue abierta: sigue en el tope
    assert runs(migrator)[-1][0] == third


def test_a_task_that_fails_rolls_back_its_run_and_an_inactive_member_is_coded(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    migrator.execute(ON)
    waiting(w, assigned_user_id=w.vera.pk)
    real = create_automation_task
    errors = [RuntimeError(SECRET), BadReference("assigned_user_id")]

    def broken(*args: Any, **kwargs: Any) -> Any:
        real(*args, **kwargs)  # creadas y, con el error, deshechas con su ejecución
        raise errors.pop(0)

    monkeypatch.setattr(sweep, "create_automation_task", broken)
    assert tick(w) == Counter(failed=1)
    assert tick(w, minutes=2) == Counter(failed=1)
    assert [r[3:5] + (r[6], r[7]) for r in runs(migrator)] == [("FAILED", "MEMBER_INACTIVE", 2, [])]
    assert tasks_(migrator) == []
    monkeypatch.setattr(sweep, "create_automation_task", real)
    assert tick(w, minutes=4) == Counter(created=1)
    assert len(tasks_(migrator)) == 1


def test_a_close_that_fails_is_counted_and_waits_behind_the_others(
    w: NS, migrator: DB, monkeypatch: MP, caplog: LOGS
) -> None:
    migrator.execute(ON)
    stuck, other = (waiting(w, assigned_user_id=w.vera.pk) for _ in range(2))
    assert tick(w) == Counter(created=2)
    answer(w, stuck)
    answer(w, other)
    real = cancel_automation_task

    def locked(ctx: TenantContext, **kwargs: Any) -> bool:
        if kwargs["subject_id"] == stuck:
            raise Locked
        return real(ctx, **kwargs)

    monkeypatch.setattr(sweep, "cancel_automation_task", locked)
    monkeypatch.setattr(sweep, "MAX_PER_PASS", 1)
    assert tick(w) == Counter(close_failed=1)  # la más antigua primero
    assert tick(w) == Counter(closed=1)  # luego la otra: la que falla no la deja sin turno
    assert tick(w) == Counter(close_failed=1)
    assert {r[0]: r[3] + str(r[6]) for r in runs(migrator)} == {stuck: "DONE0", other: "CLOSED0"}
    [failed] = events(caplog, "automations.close_failed")[:1]
    assert (failed["rule"], failed["error"]) == (sweep.KEY, "Locked")
    assert SECRET[:8] not in log_text(caplog) and str(stuck) not in log_text(caplog)
    run_ = sweep.Pass(
        TenantContext(w.a, "celery"), w.rule, "ON", 1, defaults(sweep.KEY), w.clock[0]
    )
    stuck_run = migrator.execute("SELECT id FROM automation_runs WHERE subject_id = %s", [stuck])
    assert sweep.fail(run_, stuck, stuck_run.fetchone()[0], None, Locked()) == "failed"  # type: ignore[index]
    assert runs(migrator)[0][3::3] == ("DONE", 0)  # `fail` no toca una `DONE`
    monkeypatch.setattr(sweep, "cancel_automation_task", real)
    assert tick(w) == Counter(closed=1)


def evaluate_in(w: NS, results: list[Any], index: int, start: threading.Barrier | None) -> None:
    try:
        if start is not None:
            start.wait(timeout=10)
        results[index] = tasks.evaluate(str(w.a))  # la tarea de Celery, entera
    finally:
        connection.close()


def threads(*targets: Any) -> None:
    started = [threading.Thread(target=t) for t in targets]
    for thread in started:
        thread.start()
    for thread in started:
        thread.join(timeout=60)


def test_two_on_sweeps_or_a_redelivery_leave_one_task_per_recipient(w: NS, migrator: DB) -> None:
    migrator.execute(ON)
    subjects = {waiting(w, assigned_user_id=w.vera.pk) for _ in range(3)}
    w.clock[0] += dt.timedelta(days=7)
    start, results = threading.Barrier(2), list[Any]([None, None])
    threads(*(lambda i=i: evaluate_in(w, results, i, start) for i in range(2)))
    assert sum(r.get("created", 0) for r in results) == 3  # la otra: `skipped_locked` o nada
    evaluate_in(w, results, 0, None)  # una reentrega después
    assert results[0] == {}
    assert sorted(r[0] for r in runs(migrator)) == sorted(subjects)
    assert len(tasks_(migrator)) == 3


def test_without_the_pass_lock_the_unique_keys_still_leave_one_task(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    monkeypatch.setattr(sweep, "_lock_key", lambda _: f"t:{threading.get_ident()}")  # otro cada uno
    migrator.execute(ON)
    convo = waiting(w, assigned_user_id=w.vera.pk)
    w.clock[0] += dt.timedelta(days=7)
    real, both = sweep.recipients, threading.Barrier(2)

    def together(*args: Any) -> list[UUID]:
        both.wait(timeout=10)  # las dos dentro de su transacción, antes del INSERT
        return real(*args)

    monkeypatch.setattr(sweep, "recipients", together)
    results = list[Any]([None, None])
    threads(*(lambda i=i: evaluate_in(w, results, i, None) for i in range(2)))
    assert sorted(results, key=str) == [{"created": 1}, {"skipped": 1}]  # ON CONFLICT DO NOTHING
    assert len(tasks_(migrator)) == 1
    migrator.execute("UPDATE automation_runs SET status = 'SKIPPED', reason = 'CAPPED'")
    migrator.execute("UPDATE tasks SET deleted_at = now()")  # un reintento de una que no tiene
    holding, go = threading.Event(), threading.Event()

    def hold(*args: Any) -> list[UUID]:
        holding.set()
        go.wait(timeout=10)  # la fila sigue bloqueada mientras la otra pasada lo intenta
        return real(*args)

    monkeypatch.setattr(sweep, "recipients", hold)
    first = threading.Thread(target=evaluate_in, args=(w, results, 0, None))
    first.start()
    assert holding.wait(timeout=10)
    monkeypatch.setattr(sweep, "recipients", real)
    assert tick(w, seconds=0) == Counter(skipped=1)  # SKIP LOCKED: no espera ni duplica
    go.set()
    first.join(timeout=30)
    assert results[0] == {"created": 1}
    live = migrator.execute("SELECT count(*) FROM tasks WHERE deleted_at IS NULL").fetchone()
    assert live == (1,) and [r[0] for r in runs(migrator)] == [convo]


def test_a_pass_lock_held_elsewhere_or_lost_mid_pass_stops_it(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    key = sweep._lock_key(TenantContext(w.a, "celery"))
    waiting(w, assigned_user_id=w.vera.pk)
    waiting(w, assigned_user_id=w.vera.pk)
    migrator.execute(sweep.LOCK, [key])
    assert tick(w) == Counter(skipped_locked=1) and runs(migrator) == []
    migrator.execute(sweep.UNLOCK, [key])
    real = sweep.recipients

    def lose(*args: Any) -> list[UUID]:
        with connection.cursor() as cursor:  # la sesión de la pasada lo pierde
            cursor.execute(sweep.UNLOCK, [key])
        migrator.execute(sweep.LOCK, [key])  # y otra sesión lo toma: no es el suyo
        return real(*args)

    monkeypatch.setattr(sweep, "recipients", lose)
    assert tick(w) == Counter(simulated=1, stopped=1)
    migrator.execute(sweep.UNLOCK, [key])
    monkeypatch.setattr(sweep, "recipients", real)
    monkeypatch.setattr(sweep, "UNLOCK", "SELECT no_such_function(%s)")
    assert tick(w) == Counter(simulated=1)  # no se puede soltar: se cierra la conexión
    held = migrator.execute(
        "SELECT count(*) FROM pg_locks l, hashtextextended(%s, 0) k WHERE l.locktype ="
        " 'advisory' AND l.classid = ((k >> 32) & 4294967295)::oid"
        " AND l.objid = (k & 4294967295)::oid", [key],
    ).fetchone()  # fmt: skip
    assert held == (0,)


def test_a_locked_run_row_is_skipped_not_waited_for(w: NS, migrator: DB) -> None:
    convo = waiting(w, assigned_user_id=w.vera.pk)
    assert tick(w) == Counter(simulated=1)
    answer(w, convo)
    with as_app(w.a) as other:  # al salir, también si falla, suelta la fila
        other.execute("SELECT 1 FROM automation_runs FOR UPDATE")
        assert tick(w) == Counter(skipped=1)  # ni espera ni falla: la pasada siguiente
    assert tick(w) == Counter(closed=1)


def test_the_storm_window_and_a_suspended_organization(
    w: NS, migrator: DB, monkeypatch: MP, caplog: LOGS
) -> None:
    monkeypatch.setattr(sweep, "MAX_PER_PASS", 1)
    for _ in range(4):
        waiting(w, assigned_user_id=w.vera.pk)
    assert tick(w) == tick(w) == Counter(simulated=1, capped_pass=1)
    migrator.execute("UPDATE automation_runs SET created_at = now() - interval '171 seconds'")
    assert tick(w) == Counter(simulated=1, capped_pass=1)
    assert events(caplog, "automations.storm") == []  # fuera de la ventana de 170 s
    migrator.execute("UPDATE organizations SET status = 'SUSPENDED' WHERE id = %s", [w.a])
    assert tasks.evaluate(str(w.a)) == {} and len(runs(migrator)) == 3


def test_a_locked_task_times_out_and_the_rule_off_retires_it_later(w: NS, migrator: DB) -> None:
    migrator.execute(ON)
    waiting(w, assigned_user_id=w.vera.pk)
    assert tick(w) == Counter(created=1)
    migrator.execute("UPDATE automation_rules SET mode = 'OFF'")
    out: list[Counter[str]] = []

    def sweep_once() -> None:
        try:
            out.append(tick(w))
        finally:
            connection.close()

    with as_app(w.a) as other:  # una persona tiene la tarea bloqueada
        other.execute("SELECT 1 FROM tasks FOR UPDATE")
        thread = threading.Thread(target=sweep_once)
        thread.start()
        thread.join(timeout=20)  # `lock_timeout` de 5 s; sin él, esperaría sin fin
        stuck = thread.is_alive()
    thread.join(timeout=30)
    assert not stuck and out == [Counter(close_failed=1)]
    assert tick(w) == Counter(retired=1)
    assert [t[2] for t in tasks_(migrator)] == ["CANCELLED"]


def test_a_recipient_at_the_cap_gets_no_task_and_others_still_do(w: NS, migrator: DB) -> None:
    more_assigners(w, 1)  # ana, sam y uno más: los tres posibles
    migrator.execute(ON + ", params = '{\"max_open_per_user\": 1}'")
    hers = waiting(w, assigned_user_id=w.ana.pk)
    assert tick(w) == Counter(created=1)  # ana: su tarea, en el tope
    with tenant_scope(ctx(w.a)):  # ni manuales, ni borradas, ni sin conversación cuentan
        for over in ({"source": "MANUAL", "conversation_id": hers}, {"source": "AUTOMATION",
                     "conversation_id": hers, "deleted_at": timezone.now()},
                     {"source": "AUTOMATION"}):  # fmt: skip
            Task.objects.create(title="Otra", assigned_user_id=w.sam.pk, **over)
    convo = waiting(w)
    assert tick(w) == Counter(created=1)
    [(who,)] = migrator.execute(
        "SELECT recipients FROM automation_runs WHERE subject_id = %s", [convo]
    ).fetchall()
    mine = [t[1] for t in tasks_(migrator) if t[5] == convo]
    assert w.ana.pk not in who and len(who) == 2 and sorted(mine) == sorted(who)


def test_the_retry_index_migration_rebuilds_an_invalid_one_and_refuses_another(
    w: NS, migrator: DB
) -> None:
    editor = SimpleNamespace(connection=migrator)
    drop, index = RETRY_IDX.DROP, RETRY_IDX.INDEX
    for _ in range(2):  # dos filas con la misma clave: el índice único deja uno `INVALID`
        migrator.execute(
            "INSERT INTO automation_runs (organization_id, rule_id, rule_version, rule_key,"
            " subject_type, subject_id, episode_at, step, mode, status, updated_at) VALUES (%s,"
            " %s, 1, %s, 'conversation', gen_random_uuid(), now(), 1, 'SIMULATE', 'DONE', %s)",
            [w.a, w.rule, sweep.KEY, BASE],
        )  # fmt: skip
    try:
        migrator.execute(drop)
        with pytest.raises(psycopg.errors.UniqueViolation):
            migrator.execute(f"CREATE UNIQUE INDEX CONCURRENTLY {index} ON automation_runs"
                             " (organization_id, rule_id, updated_at)")  # fmt: skip
        assert migrator.execute(RETRY_IDX.STATE, [index]).fetchone()[0] is False  # type: ignore[index]
        RETRY_IDX.create(None, editor)
        assert migrator.execute(RETRY_IDX.STATE, [index]).fetchone() == (True, RETRY_IDX.DEFINITION)
        migrator.execute(drop)
        migrator.execute(f"CREATE INDEX {index} ON automation_runs (organization_id)")
        with pytest.raises(RuntimeError, match="otra definición"):
            RETRY_IDX.create(None, editor)
    finally:
        migrator.execute(drop)
        RETRY_IDX.create(None, editor)
