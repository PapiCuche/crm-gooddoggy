"""F11-06 (#1181; ADR-049 §5, D-F11-03, D-F11-04): el escalado, paso 2 de «Conversación sin
respuesta», con PostgreSQL, `crm_app`, hilos y conexiones reales; el reloj de la pasada se mueve
(`sweep.clock`). Datos ficticios. Las pruebas del paso 1 están en `test_automations_sweep.py`."""

import datetime as dt
import threading
from collections import Counter
from typing import Any
from uuid import UUID

import pytest
from django.conf import settings

from apps.automations import sweep
from apps.automations.params import defaults
from apps.conversations.models import Conversation
from apps.tasks.automation import create_automation_task
from core.tenancy.context import TenantContext
from core.tenancy.scope import tenant_scope
from tests.factories import make_user
from tests.logs import log_text
from tests.test_authorization import give
from tests.test_automations_sweep import (
    DB,
    LOGS,
    MP,
    NS,
    ON,
    SECRET,
    STATE,
    answer,
    crm,
    evaluate_in,
    more_assigners,
    rule,
    runs,
    tasks_,
    threads,
    tick,
    w,
    waiting,
)
from tests.test_memberships import ctx, join
from tests.test_team_members import add

__all__ = ["crm", "w"]
pytestmark = pytest.mark.usefixtures("tenant_db")
STEPS = (  # por paso: sujeto, episodio, modo, estado, motivo, destinatarios, intentos, tareas
    "SELECT step, subject_id, episode_at, mode, status, reason, recipients, attempts, task_ids"
    " FROM automation_runs ORDER BY step, created_at, id"
)
SUPERVISOR = "UPDATE team_members SET team_role = 'SUPERVISOR' WHERE membership_id = %s"


SIMULATE = "UPDATE automation_rules SET mode = 'SIMULATE', simulate_since = now()"
FINGERPRINT = (  # lo que el barrido nunca cambia: filas enteras y el conteo de eventos
    "SELECT"
    " (SELECT md5(coalesce(string_agg(t::text, ',' ORDER BY t.id), '')) FROM conversations t),"
    " (SELECT md5(coalesce(string_agg(t::text, ',' ORDER BY t.id), '')) FROM quotes t),"
    " (SELECT md5(coalesce(string_agg(t::text, ',' ORDER BY t.id), '')) FROM opportunities t),"
    " (SELECT md5(coalesce(string_agg(t::text, ',' ORDER BY t.id), '')) FROM messages t),"
    " (SELECT count(*) FROM outbox_events)"
)


def steps(migrator: DB, step: int = 2) -> list[tuple[Any, ...]]:
    return [r[1:] for r in migrator.execute(STEPS).fetchall() if r[0] == step]


def quiet(w: NS, migrator: DB, **step: int) -> Counter[str]:
    """Una pasada que no cambia conversaciones, cotizaciones, oportunidades, mensajes ni eventos."""
    before = migrator.execute(FINGERPRINT).fetchone()
    done = tick(w, None, **step)
    assert migrator.execute(FINGERPRINT).fetchone() == before
    return done


def rewait(w: NS, convo: UUID, at: dt.datetime) -> None:
    """Respondida y, antes de la pasada siguiente, otra vez esperando desde `at` (sin mensajes, la
    hora es `last_message_at`)."""
    answer(w, convo)
    with tenant_scope(ctx(w.a)):
        Conversation.objects.filter(pk=convo).update(
            last_message_direction="INBOUND", last_message_at=at
        )


def test_simulate_escalates_45_minutes_after_step_one_only_writing_a_run(
    w: NS, migrator: DB, monkeypatch: MP, caplog: LOGS
) -> None:
    migrator.execute(SUPERVISOR, [w.m["sam"]])
    convo = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    before = migrator.execute(STATE).fetchone()
    assert tick(w) == Counter(simulated=1)  # paso 1: la asignada
    assert tick(w, minutes=44, seconds=59) == Counter()
    migrator.execute(
        "INSERT INTO automation_switches (organization_id, paused, changed_at)"
        " VALUES (%s, true, now())", [w.a],
    )  # fmt: skip
    assert tick(w, seconds=1) == Counter()  # pausada: tampoco escala
    migrator.execute("UPDATE automation_switches SET paused = false")
    monkeypatch.setattr(settings, "AUTOMATIONS_ENABLED", False)
    assert tick(w, seconds=0) == Counter()  # interruptor global apagado: tampoco
    monkeypatch.setattr(settings, "AUTOMATIONS_ENABLED", True)
    assert tick(w, seconds=0) == Counter(step2_simulated=1)  # justo a los 45 min
    [(subject, episode, mode, state, reason, who, attempts, made)] = steps(migrator)
    assert (subject, mode, state, reason, who, attempts, made) == (
        convo, "SIMULATE", "DONE", None, [w.sam.pk], 0, [],
    )  # fmt: skip
    assert episode == steps(migrator, 1)[0][1]  # el mismo episodio
    assert tick(w, minutes=1) == tick(w) == Counter()  # una vez por episodio
    assert migrator.execute(STATE).fetchone() == before  # ni mensajes, ni eventos, ni estados
    assert migrator.execute("SELECT count(*) FROM tasks").fetchone() == (0,)
    assert SECRET[:8] not in log_text(caplog) and str(convo) not in log_text(caplog)


def test_on_creates_urgent_tasks_once_and_closing_or_off_cancels_both_steps(
    w: NS, migrator: DB
) -> None:
    more_assigners(w)  # ana, sam y dos más ven y asignan: el paso 1 a tres, el 2 al cuarto
    migrator.execute(ON)
    answered, retired = waiting(w), waiting(w)
    assert quiet(w, migrator) == Counter(created=2)
    first = {r[0]: set(r[5]) for r in steps(migrator, 1)}
    assert quiet(w, migrator, minutes=45) == Counter(step2_created=2)
    assert quiet(w, migrator, minutes=45) == Counter()
    for subject, _, mode, state, _, who, _, ids in steps(migrator):
        assert (mode, state, len(who), len(ids)) == ("ON", "DONE", 1, 1)
        assert not first[subject] & set(who)  # sin repetir a quien recibió el paso 1
        row = migrator.execute(
            "SELECT type, priority, source, due_at, created_by_user_id, conversation_id,"
            " assigned_user_id, title FROM tasks WHERE id = %s", [ids[0]],
        ).fetchone()  # fmt: skip
        assert row is not None
        assert row[:7] == ("MESSAGE", "URGENT", "AUTOMATION", w.clock[0] - dt.timedelta(minutes=45),
                           None, subject, who[0])  # fmt: skip
        assert row[7].endswith("sigue sin respuesta")
        audit = migrator.execute(
            "SELECT actor_type, metadata ->> 'step' FROM audit_logs WHERE action = 'task.created'"
            " AND entity_id = %s", [ids[0]],
        ).fetchall()  # fmt: skip
        assert audit == [("SYSTEM", "2")]
    assert len(tasks_(migrator)) == 8
    answer(w, answered)
    assert quiet(w, migrator) == Counter(closed=2)  # los dos pasos, a cualquier hora
    migrator.execute("UPDATE automation_rules SET mode = 'OFF'")
    assert quiet(w, migrator) == Counter(retired=2)
    assert {r[3:5] for r in runs(migrator)} == {("CLOSED", "RESOLVED"), ("CLOSED", "RULE_CHANGED")}
    assert {t[2] for t in tasks_(migrator)} == {"CANCELLED"}
    cancelled = migrator.execute(
        "SELECT count(*) FROM audit_logs WHERE action = 'task.cancelled'"
    ).fetchone()
    assert cancelled == (8,) and {r[0] for r in runs(migrator)} == {answered, retired}


def test_supervisors_who_see_it_else_assigners_never_the_step_one_ones(w: NS, migrator: DB) -> None:
    bea = w.m["bea"]
    add(w.a, w.team, bea, team_role="SUPERVISOR")
    give(w.a, bea, {"conversations.view": "OWN"})  # supervisora que no la ve: no aplica
    hidden = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    unassigned = waiting(w)  # sin equipo: el paso 1 ya fue a todos los que asignan y la ven
    assert tick(w) == Counter(simulated=2)
    assert tick(w, minutes=45) == Counter(step2_simulated=1, step2_no_recipient=1)
    found = {r[0]: r[3:6] for r in steps(migrator)}
    assigners = sorted([w.ana.pk, w.sam.pk])
    assert found == {hidden: ("DONE", None, assigners),
                     unassigned: ("SKIPPED", "NO_RECIPIENT", [])}  # fmt: skip
    give(w.a, bea, {"conversations.view": "TEAM"})
    seen = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    more_assigners(w, 1)
    assert tick(w, minutes=1) == Counter(simulated=1)  # sin nadie: no se reescribe cada pasada
    assert tick(w, minutes=44) == Counter(step2_simulated=1)  # el reintento, un escalado después
    assert tick(w, minutes=1) == Counter(step2_simulated=1)
    found = {r[0]: r[3:6] for r in steps(migrator)}
    assert found[seen] == ("DONE", None, [w.bea.pk])  # el supervisor del equipo, antes
    [newcomer] = found[unassigned][2]
    assert found[unassigned][:2] == ("DONE", None) and newcomer not in assigners


def test_counted_from_step_one_done_in_hours_never_with_step_one_at_opening(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    migrator.execute(SUPERVISOR, [w.m["sam"]])
    retried = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    real, errors = sweep.recipients, [RuntimeError(SECRET)]

    def broken(*args: Any) -> list[UUID]:
        if errors:
            raise errors.pop()
        return real(*args)

    monkeypatch.setattr(sweep, "recipients", broken)
    assert tick(w) == Counter(failed=1)
    assert tick(w, minutes=2) == Counter(simulated=1)  # FAILED → DONE ahora, no antes
    assert tick(w, minutes=44) == Counter()  # 46 min desde el episodio, 44 desde el `DONE`
    assert tick(w, minutes=1) == Counter(step2_simulated=1)
    migrator.execute("UPDATE automation_rules SET params = '{\"escalate_after_minutes\": 30}'")
    late = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    assert tick(w, days=5, hours=5, minutes=43) == Counter(simulated=1)  # sábado 18:30 en Lima
    assert tick(w, minutes=30) == Counter()  # 19:00: cerró
    assert tick(w, hours=14) == Counter()  # domingo 09:00
    fresh = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    assert tick(w, days=1) == Counter(simulated=1, step2_simulated=1)  # lunes 09:00
    found = {r[0] for r in steps(migrator)}
    assert found == {retried, late} and fresh in {r[0] for r in steps(migrator, 1)}


def test_a_skipped_step_one_never_escalates_and_the_cap_is_shared(w: NS, migrator: DB) -> None:
    migrator.execute(SUPERVISOR, [w.m["sam"]])
    migrator.execute("UPDATE automation_rules SET params = '{\"max_open_per_user\": 1}'")
    first, capped = (waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
                     for _ in range(2))  # fmt: skip
    assert tick(w) == Counter(simulated=1, capped=1)
    assert tick(w, minutes=45) == Counter(step2_simulated=1, capped=1)  # nada de la `SKIPPED`
    anas = waiting(w, assigned_user_id=w.ana.pk, assigned_team_id=w.team)
    assert tick(w, minutes=1) == Counter(simulated=1, capped=1)
    assert tick(w, minutes=45) == Counter(step2_capped=1, capped=1)  # sam, en su tope
    answer(w, first)
    assert tick(w) == Counter(closed=2, simulated=1, step2_simulated=1)  # libera a los dos
    assert {r[0]: r[3] for r in steps(migrator)} == {first: "CLOSED", anas: "DONE"}
    assert {r[0] for r in steps(migrator, 1) if r[3] == "DONE"} == {capped, anas}


def test_a_failed_escalation_retries_as_step_two_and_shares_the_pass_cap(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    migrator.execute(SUPERVISOR, [w.m["sam"]])
    migrator.execute(ON)
    first = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    assert tick(w) == Counter(created=1)
    later = [waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team) for _ in range(2)]
    real = create_automation_task

    def broken(*args: Any, **kwargs: Any) -> Any:
        if kwargs["step"] == 2:
            raise RuntimeError(SECRET)
        return real(*args, **kwargs)

    monkeypatch.setattr(sweep, "create_automation_task", broken)
    monkeypatch.setattr(sweep, "MAX_PER_PASS", 2)
    assert tick(w, minutes=45) == Counter(step2_failed=1, created=1, capped_pass=1)  # escala antes
    assert [r[:1] + r[3:5] + r[6:] for r in steps(migrator)] == [
        (first, "FAILED", "DB_ERROR", 1, [])]  # fmt: skip
    assert len(tasks_(migrator)) == 2  # la del paso 2 se deshizo con su ejecución
    monkeypatch.setattr(sweep, "create_automation_task", real)
    assert tick(w, minutes=1) == Counter(created=1)  # la otra; el reintento espera 2 min
    assert tick(w, minutes=1) == Counter(step2_created=1)
    assert [r[3:5] + (r[6],) for r in steps(migrator)] == [("DONE", None, 1)]  # el intento queda
    assert {r[0] for r in steps(migrator, 1)} == {first, *later}
    assert [t[1] for t in tasks_(migrator)] == [w.vera.pk] * 3 + [w.sam.pk]


def test_step_one_queries_ignore_step_two_runs(w: NS, migrator: DB) -> None:
    """M23 (revisión de #1219): el filtro `step = 1` del paso 1, con ejecuciones del paso 2."""
    lone, recent, earlier = (waiting(w, assigned_user_id=w.vera.pk) for _ in range(3))
    w.clock[0] += dt.timedelta(days=7)
    for subject, state, closed in (
        (lone, "DONE", None),
        (recent, "CLOSED", w.clock[0] - dt.timedelta(minutes=1)),
        (earlier, "CLOSED", w.clock[0] - dt.timedelta(hours=1)),
    ):
        migrator.execute(
            "INSERT INTO automation_runs (organization_id, rule_id, rule_version, rule_key,"
            " subject_type, subject_id, episode_at, step, mode, status, closed_at) VALUES (%s, %s,"
            " 1, %s, 'conversation', %s, %s, 2, 'SIMULATE', %s, %s)",
            [w.a, w.rule, sweep.KEY, subject, w.clock[0] - dt.timedelta(days=1), state, closed],
        )  # fmt: skip
    assert tick(w, seconds=0) == Counter(simulated=3)  # ni la abierta ni las cerradas bloquean
    since = dict(migrator.execute("SELECT id, awaiting_reply_since FROM conversations").fetchall())
    assert {r[0]: r[1] for r in steps(migrator, 1)} == {
        s: since[s] for s in (lone, recent, earlier)
    }


def test_other_organizations_escalate_only_their_own(w: NS, migrator: DB) -> None:
    rule(migrator, w.b)
    give(w.b, w.m_luis, {"conversations.view": "ORGANIZATION", "conversations.assign": None})
    other = make_user(email="otro-b@example.com")
    give(w.b, join(w.b, other).pk, {"conversations.view": "ORGANIZATION",
                                    "conversations.assign": None})  # fmt: skip
    theirs = waiting(w, org=w.b, assigned_user_id=w.luis.pk)
    mine = waiting(w, assigned_user_id=w.vera.pk)
    assert tick(w) == Counter(simulated=1)
    assert tick(w, org=w.b, seconds=0) == Counter(simulated=1)
    assert tick(w, minutes=45) == Counter(step2_simulated=1)  # solo la de A
    assert {r[0] for r in steps(migrator)} == {mine}
    assert tick(w, org=w.b, seconds=0) == Counter(step2_simulated=1)
    [(who,)] = migrator.execute(
        "SELECT recipients FROM automation_runs WHERE organization_id = %s AND step = 2", [w.b]
    ).fetchall()
    assert who == [other.pk] and theirs in {r[0] for r in steps(migrator)}


def test_two_passes_or_none_locked_leave_one_escalation_per_recipient(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    migrator.execute(SUPERVISOR, [w.m["sam"]])
    migrator.execute(ON)
    for _ in range(2):
        waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    assert tick(w) == Counter(created=2)
    w.clock[0] += dt.timedelta(minutes=45)
    start, results = threading.Barrier(2), list[Any]([None, None])
    threads(*(lambda i=i: evaluate_in(w, results, i, start) for i in range(2)))
    assert sum(r.get("step2_created", 0) for r in results) == 2  # la otra: `skipped_locked`
    assert len(tasks_(migrator)) == 4
    monkeypatch.setattr(sweep, "_lock_key", lambda _: f"t:{threading.get_ident()}")  # sin candado
    third = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    assert tick(w) == Counter(created=1)
    w.clock[0] += dt.timedelta(minutes=45)
    real, both = sweep.recipients, threading.Barrier(2)

    def together(*args: Any) -> list[UUID]:
        both.wait(timeout=10)  # las dos dentro de su transacción, antes del INSERT
        return real(*args)

    monkeypatch.setattr(sweep, "recipients", together)
    threads(*(lambda i=i: evaluate_in(w, results, i, None) for i in range(2)))
    assert sorted(results, key=str) == [{"step2_created": 1}, {"step2_skipped": 1}]
    found = [r for r in steps(migrator) if r[0] == third]
    assert len(found) == 1 and len(tasks_(migrator)) == 6


def test_another_mode_an_answered_or_a_stale_step_two_never_escalates(w: NS, migrator: DB) -> None:
    migrator.execute(SUPERVISOR, [w.m["sam"]])
    switched, answered, closed, stale = (
        waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team) for _ in range(4)
    )
    assert tick(w) == Counter(simulated=4)
    answer(w, answered)
    run_ = sweep.Pass(TenantContext(w.a, "celery"), w.rule, "SIMULATE", 1,
                      defaults(sweep.KEY), w.clock[0])  # fmt: skip
    with sweep._pass_lock(run_.ctx):  # el paso 1 acaba de quedar en `DONE`: aún no
        assert sweep.claim(run_, switched, None, Counter(), 2) == "skipped"
    first = {r[0]: r[1] for r in steps(migrator, 1)}
    for subject, state, episode in (
        (closed, "CLOSED", first[closed]),  # ya escaló este episodio
        (stale, "DONE", first[stale] - dt.timedelta(days=1)),
    ):
        migrator.execute(
            "INSERT INTO automation_runs (organization_id, rule_id, rule_version, rule_key,"
            " subject_type, subject_id, episode_at, step, mode, status, closed_at) VALUES (%s, %s,"
            " 1, %s, 'conversation', %s, %s, 2, 'SIMULATE', %s, CASE WHEN %s = 'CLOSED' THEN"
            " now() END)", [w.a, w.rule, sweep.KEY, subject, episode, state, state],
        )  # fmt: skip
    assert tick(w, minutes=45) == Counter(closed=1, step2_simulated=1)  # ni la respondida
    late = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    assert tick(w, minutes=1) == Counter(simulated=1)
    migrator.execute(ON)
    assert tick(w, minutes=1) == Counter(created=4)  # el paso 1 de `ON`, de nuevo
    assert tick(w, minutes=44) == Counter()  # 45 desde el de `SIMULATE` de `late`, 44 en `ON`
    assert tick(w, minutes=1) == Counter(step2_created=4)
    assert {r[0] for r in steps(migrator) if r[2] == "ON"} == {switched, closed, stale, late}
    with tenant_scope(ctx(w.a)) as system:  # el paso 2 nunca va por la persona asignada
        mine = Conversation.objects.get(pk=switched)
        assert sweep.recipients(system, mine, 3, []) == [w.sam.pk]
        assert sweep.recipients(system, mine, 3) == [w.vera.pk]


def test_escalations_beyond_the_pass_cap_wait_for_the_next_pass(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    migrator.execute(SUPERVISOR, [w.m["sam"]])
    for _ in range(2):
        waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    assert tick(w) == Counter(simulated=2)
    monkeypatch.setattr(sweep, "MAX_PER_PASS", 1)
    assert tick(w, minutes=45) == Counter(step2_simulated=1, capped_pass=1)
    assert tick(w, minutes=1) == Counter(step2_simulated=1)
    assert len(steps(migrator)) == 2


def test_a_wait_that_started_again_after_step_one_never_escalates(w: NS, migrator: DB) -> None:
    migrator.execute(SUPERVISOR, [w.m["sam"]])
    beats = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    assert tick(w) == Counter(simulated=1)
    rewait(w, beats, w.clock[0] + dt.timedelta(minutes=40))  # entre dos pasadas, sin pausa
    assert tick(w, minutes=45) == tick(w, minutes=45) == Counter()  # otra espera: no escala
    run_ = sweep.Pass(TenantContext(w.a, "celery"), w.rule, "SIMULATE", 1, defaults(sweep.KEY),
                      w.clock[0])  # fmt: skip
    with sweep._pass_lock(run_.ctx):  # el reclamo lo vuelve a mirar en su transacción
        assert sweep.claim(run_, beats, None, Counter(), 2) == "skipped"
    migrator.execute(ON)
    paused = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
    assert tick(w) == Counter(created=2)  # las dos, en `ON`; `beats`, desde su espera nueva
    migrator.execute(
        "INSERT INTO automation_switches (organization_id, paused, changed_at)"
        " VALUES (%s, true, now())", [w.a],
    )  # fmt: skip
    assert tick(w, hours=1) == Counter()
    rewait(w, paused, w.clock[0] + dt.timedelta(minutes=59))  # respondida y otra vez, en pausa
    assert tick(w, hours=1) == Counter()
    migrator.execute("UPDATE automation_switches SET paused = false")
    assert tick(w, minutes=1) == Counter(step2_created=1)  # al reanudar: `beats`, no `paused`
    on = [r[:2] for r in steps(migrator, 1) if r[2] == "ON" and r[0] == beats]
    assert [r[:2] for r in steps(migrator) if r[2] == "ON"] == on  # su episodio de `ON`
    assert len(tasks_(migrator)) == 3  # `paused` espera desde hace 2 minutos: no escala


def test_the_per_person_cap_holds_between_escalations_of_one_pass(w: NS, migrator: DB) -> None:
    migrator.execute(SUPERVISOR, [w.m["sam"]])
    migrator.execute(ON + ", params = '{\"max_open_per_user\": 1}'")
    for who in (w.vera, w.ana):
        waiting(w, assigned_user_id=who.pk, assigned_team_id=w.team)
    assert tick(w) == Counter(created=2)
    assert tick(w, minutes=45) == Counter(step2_created=1, step2_capped=1)  # sam, una sola
    urgent = migrator.execute("SELECT assigned_user_id FROM tasks WHERE priority = 'URGENT'")
    assert urgent.fetchall() == [(w.sam.pk,)]


def test_each_mode_escalates_from_its_own_step_one(w: NS, migrator: DB) -> None:
    convo = waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)  # sin supervisores
    migrator.execute(ON)
    assert tick(w) == Counter(created=1)  # el paso 1 de `ON`: vera
    with tenant_scope(ctx(w.a)):
        Conversation.objects.filter(pk=convo).update(assigned_user_id=w.ana.pk)
    migrator.execute(SIMULATE)
    assert tick(w, minutes=30) == Counter(simulated=1)  # el de `SIMULATE`: ana
    migrator.execute(ON)
    assert tick(w, minutes=15) == Counter(step2_created=1)
    migrator.execute(SIMULATE)
    assert tick(w, minutes=30) == Counter(step2_simulated=1)
    found = {r[2]: r[5] for r in steps(migrator)}  # sin los destinatarios del paso 1 de su modo
    assert found == {"ON": sorted([w.ana.pk, w.sam.pk]), "SIMULATE": [w.sam.pk]}


def test_a_step_one_without_anyone_is_tried_again_the_next_pass(w: NS, migrator: DB) -> None:
    rule(migrator, w.b)
    waiting(w, org=w.b)  # en B nadie la ve ni asigna
    assert tick(w, org=w.b) == Counter(no_recipient=1)
    give(w.b, w.m_luis, {"conversations.view": "ORGANIZATION", "conversations.assign": None})
    assert tick(w, org=w.b, minutes=1) == Counter(simulated=1)  # la espera es solo del paso 2


def test_a_step_two_retry_that_no_longer_applies_gives_up_its_turn(
    w: NS, migrator: DB, monkeypatch: MP
) -> None:
    migrator.execute(SUPERVISOR, [w.m["sam"]])
    migrator.execute("UPDATE automation_rules SET params = '{\"max_open_per_user\": 1}'")
    held, capped = (waiting(w, assigned_user_id=w.vera.pk, assigned_team_id=w.team)
                    for _ in range(2))  # fmt: skip
    assert tick(w) == Counter(simulated=1, capped=1)
    migrator.execute(  # un paso 2 `CAPPED` de su episodio, el reintento más antiguo
        "INSERT INTO automation_runs (organization_id, rule_id, rule_version, rule_key,"
        " subject_type, subject_id, episode_at, step, mode, status, reason, updated_at)"
        " SELECT organization_id, rule_id, 1, rule_key, subject_type, subject_id, episode_at, 2,"
        " mode, 'SKIPPED', 'CAPPED', %s FROM automation_runs WHERE subject_id = %s",
        [w.clock[0] - dt.timedelta(hours=1), held],
    )  # fmt: skip
    rewait(w, held, w.clock[0] + dt.timedelta(minutes=1))  # y la espera volvió a empezar
    migrator.execute("UPDATE automation_rules SET params = '{\"max_open_per_user\": 2}'")
    monkeypatch.setattr(sweep, "MAX_PER_PASS", 2)  # un solo turno de reintento por pasada
    assert tick(w, minutes=2) == Counter(step2_skipped=1)  # no escala y pasa detrás
    assert tick(w, minutes=1) == Counter(simulated=1)  # el reintento del paso 1 sí corre
    assert {r[0]: r[3:5] for r in steps(migrator)} == {held: ("SKIPPED", "CAPPED")}
    assert {r[0]: r[3] for r in steps(migrator, 1)} == {held: "DONE", capped: "DONE"}
