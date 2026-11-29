"""F11-09 (#1182; ADR-049 §5, D-F11-03): «Cotización enviada sin respuesta», con PostgreSQL,
`crm_app`, hilos y conexiones reales; el reloj de la pasada se mueve (`sweep.clock`). Datos
ficticios. La maquinaria compartida está probada en `test_automations_sweep.py`."""

import datetime as dt
import threading
from collections import Counter
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from django.db.models.expressions import RawSQL

from apps.automations import quote_rule, retention, sweep
from apps.automations.params import defaults
from apps.automations.quote_rule import KEY, QuotePass
from apps.deals.seed import ensure_default_pipeline
from apps.quotes.models import Quote
from core.tenancy.context import TenantContext
from core.tenancy.scope import tenant_scope
from tests.logs import log_text
from tests.test_automations_escalation import FINGERPRINT
from tests.test_automations_retention import ids, put
from tests.test_automations_sweep import BASE, DB, LOGS, MP, NS, ON, crm, evaluate_in, threads, w
from tests.test_memberships import ctx
from tests.test_opportunities_tables import make
from tests.test_quotes_read_api import make_quote

__all__ = ["crm", "w"]
pytestmark = pytest.mark.usefixtures("tenant_db")
H = dt.timedelta(hours=1)
RUNS = (
    "SELECT step, subject_id, episode_at, mode, status, reason, recipients, task_ids FROM"
    " automation_runs WHERE rule_key = 'quote.no_response' ORDER BY created_at, step, id"
)
TASKS = (
    "SELECT type, priority, source, due_at, created_by_user_id, quote_id, contact_id,"
    " opportunity_id, assigned_user_id, title, status, cancel_reason FROM tasks ORDER BY created_at"
)
TXN_NOW = RawSQL("now()", [])  # el reloj de la transacción, como exige `quotes_revision_chain`
SUSPEND = "UPDATE organization_memberships SET status = %s WHERE id = %s"
ISSUE = (  # como migrador: `quotes_guard` solo deja nacer borradores a `crm_app`
    "UPDATE quotes SET status = %s, sent_at = %s, valid_until = %s, company_snapshot = '{}',"
    " customer_snapshot = '{}' WHERE id = %s"
)


@pytest.fixture
def q(w: NS, migrator: DB) -> NS:
    """`w` con la regla de cotizaciones en `SIMULATE` en A (la de conversaciones, sin nada)."""
    found = migrator.execute(
        "INSERT INTO automation_rules (organization_id, key, mode, params, version,"
        " simulate_since) VALUES (%s, 'quote.no_response', 'SIMULATE', '{}', 1, now())"
        " RETURNING id", [w.a],
    ).fetchone()  # fmt: skip
    with tenant_scope(ctx(w.a)) as tenant:
        ensure_default_pipeline(tenant)  # las oportunidades
    return SimpleNamespace(**vars(w), qrule=found[0] if found else None, db=migrator)


def sent(q: NS, *, ago: float = 0, valid: float = 168, by: Any = "ana", org: UUID | None = None,
         status: str = "SENT", **over: Any) -> UUID:  # fmt: skip
    """Una cotización `SENT` hace `ago` horas (reloj de la pasada), vigente `valid` horas."""
    at = q.clock[0] - ago * H
    org = org or q.a
    contact = q.ids["plain"] if org == q.a else q.ids["b"]
    who = q.ana if by == "ana" else by
    made = make_quote(org, who, contact, **over)
    q.db.execute(ISSUE, [status, at, at + valid * H, made])
    return made


def deal(q: NS, user: Any, **over: Any) -> UUID:
    return make(q.a, contact_id=q.ids["plain"], assigned_user_id=user.pk, **over).pk  # type: ignore[no-any-return]


def tick(q: NS, org: UUID | None = None, **step: float) -> Counter[str]:
    q.clock[0] += dt.timedelta(**step)
    return sweep.evaluate(TenantContext(org or q.a, "celery"), (sweep.Pass, QuotePass))


def runs(migrator: DB) -> list[tuple[Any, ...]]:
    return migrator.execute(RUNS).fetchall()


def chosen(q: NS, quote: UUID) -> list[UUID]:
    with tenant_scope(ctx(q.a)) as system:
        return quote_rule.recipients(system, Quote.objects.get(pk=quote))


def test_simulate_at_48_hours_writes_one_run_and_touches_nothing_else(
    q: NS, migrator: DB, caplog: LOGS
) -> None:
    quote = sent(q)
    before = migrator.execute(FINGERPRINT).fetchone()
    assert tick(q, hours=47, minutes=59, seconds=59) == Counter()
    assert tick(q, seconds=1) == Counter(simulated=1)  # justo a las 48 h (miércoles 12:00)
    [(step, subject, episode, mode, state, reason, who, made)] = runs(migrator)
    assert (step, subject, mode, state, reason, who, made) == (
        1, quote, "SIMULATE", "DONE", None, [q.ana.pk], [],
    )  # fmt: skip
    assert episode == BASE  # `sent_at`
    assert tick(q, hours=1) == Counter() and len(runs(migrator)) == 1  # una vez por episodio
    assert migrator.execute(FINGERPRINT).fetchone() == before
    assert migrator.execute("SELECT count(*) FROM tasks").fetchone() == (0,)
    assert str(quote) not in log_text(caplog)


def test_the_reminder_goes_24_hours_before_expiry_and_inside_its_window_step_one_does_not(
    q: NS, migrator: DB
) -> None:
    week = sent(q, valid=120)  # vence el sábado 12:00
    short = sent(q, valid=50)  # vence el miércoles 14:00: la ventana abre a las 26 h
    assert tick(q, hours=25, minutes=59) == Counter()
    assert tick(q, minutes=1) == Counter(step2_simulated=1)  # `short`: el recordatorio
    assert tick(q, hours=22) == Counter(simulated=1)  # 48 h: `week`; `short`, ya en la ventana
    assert tick(q, hours=47, minutes=59) == Counter(closed=1)  # viernes 11:59; `short` venció
    assert tick(q, minutes=1) == Counter(step2_simulated=1)  # `week`, 24 h antes de vencer
    got = {(r[0], r[1]): r[2] for r in runs(migrator)}
    assert got == {(2, short): BASE, (1, week): BASE, (2, week): BASE}
    migrator.execute("UPDATE automation_rules SET params = '{\"before_expiry_hours\": 0}'"
                     " WHERE key = 'quote.no_response'")  # fmt: skip
    off = sent(q, ago=60, valid=61)  # sin paso 2: el paso 1, aunque venza en una hora
    assert tick(q) == Counter(simulated=1) and runs(migrator)[-1][:2] == (1, off)


def test_only_sent_or_viewed_and_valid_quotes_of_its_own_organization_count(
    q: NS, migrator: DB
) -> None:
    draft, approved = (make_quote(q.a, q.ana, q.ids["plain"]) for _ in range(2))
    migrator.execute("UPDATE quotes SET status = 'APPROVED' WHERE id = %s", [approved])
    sent(q, ago=60, valid=60)  # vence justo ahora, aunque siga `SENT`
    viewed = sent(q, ago=60, status="VIEWED")
    sent(q, ago=60, org=q.b, by=q.luis)
    assert tick(q) == Counter(simulated=1)
    assert [r[1] for r in runs(migrator)] == [viewed]
    assert tick(q, q.b, minutes=1) == Counter()  # B no tiene la regla: nada de A ni de B
    assert len(runs(migrator)) == 1


def test_working_hours_defer_both_steps_and_a_window_entirely_outside_gets_no_reminder(
    q: NS, migrator: DB
) -> None:
    q.clock[0] = BASE + 4 * 24 * H  # viernes 12:00
    friday = sent(q, valid=240)
    sent(q, valid=67)  # `lost`: vence el lunes 07:00: su ventana (domingo 07:00) cae cerrada
    assert tick(q, hours=48) == Counter()  # domingo 12:00: nada
    assert tick(q, hours=21) == Counter(simulated=1)  # lunes 09:00 (14:00 UTC): abre
    assert [r[:2] for r in runs(migrator)] == [(1, friday)]  # `lost`, sin recordatorio


def test_recipients_follow_the_deal_then_the_creator_with_their_own_scope(
    q: NS, migrator: DB
) -> None:
    assert chosen(q, sent(q, opportunity_id=deal(q, q.vera))) == [q.ana.pk]  # vera no la ve (OWN)
    assert chosen(q, sent(q, by=q.vera, opportunity_id=deal(q, q.sam))) == [q.sam.pk]  # TEAM
    gone = deal(q, q.sam, deleted_at=q.clock[0])
    assert chosen(q, sent(q, by=q.vera, opportunity_id=gone)) == [q.vera.pk]  # borrada: la autora
    theirs = sent(q, by=q.vera)
    assert chosen(q, theirs) == [q.vera.pk]
    migrator.execute(SUSPEND, ["SUSPENDED", q.m["vera"]])
    assert chosen(q, theirs) == [] and chosen(q, sent(q, by=None)) == []  # inactiva, o sin autor
    assert chosen(q, sent(q, by=q.vera, opportunity_id=deal(q, q.vera))) == []


def test_no_recipient_is_retried_hourly_and_the_cap_is_per_person_for_both_steps(
    q: NS, migrator: DB
) -> None:
    migrator.execute(SUSPEND, ["SUSPENDED", q.m["vera"]])
    alone = sent(q, ago=48, by=q.vera)
    assert tick(q, minutes=1) == Counter(no_recipient=1)
    migrator.execute(SUSPEND, ["ACTIVE", q.m["vera"]])
    assert tick(q, minutes=59) == Counter()  # `NO_RECIPIENT`: como mucho cada hora
    assert tick(q, minutes=1) == Counter(simulated=1)
    assert runs(migrator)[0][1:2] + runs(migrator)[0][4:7] == (alone, "DONE", None, [q.vera.pk])
    migrator.execute("UPDATE automation_rules SET params = '{\"max_open_per_user\": 1}'"
                     " WHERE key = 'quote.no_response'")  # fmt: skip
    first, second = sent(q, ago=48, by=q.vera), sent(q, ago=23, valid=24, by=q.vera)
    assert tick(q, minutes=1) == Counter(capped=1, step2_capped=1)
    migrator.execute("UPDATE quotes SET status = 'EXPIRED' WHERE id = %s", [alone])
    assert tick(q, minutes=1) == Counter(closed=1, step2_simulated=1, capped=1)  # libera uno
    assert tick(q, minutes=1) == Counter(capped=1)
    assert {r[1]: r[4:6] for r in runs(migrator)}[first] == ("SKIPPED", "CAPPED") and second
    # viernes: `second` venció y libera; el paso 1 de `first`, ya en la ventana, no se reintenta
    assert tick(q, hours=96) == Counter(closed=1, step2_simulated=1)


def test_in_on_the_cap_counts_open_quote_tasks_and_a_finished_one_frees_it(
    q: NS, migrator: DB
) -> None:
    migrator.execute(ON)
    migrator.execute("UPDATE automation_rules SET params = '{\"max_open_per_user\": 1}'"
                     " WHERE key = 'quote.no_response'")  # fmt: skip
    sent(q, ago=48), sent(q, ago=48)
    migrator.execute(
        "INSERT INTO automation_switches (organization_id, paused, changed_at)"
        " VALUES (%s, true, now())", [q.a],
    )  # fmt: skip
    assert tick(q, minutes=1) == Counter()  # pausada: nada
    migrator.execute("UPDATE automation_switches SET paused = false")
    assert tick(q, minutes=1) == Counter(created=1, capped=1)
    assert tick(q, minutes=1) == Counter(capped=1)  # la tarea sigue abierta
    migrator.execute("UPDATE tasks SET status = 'DONE', completed_at = now(), version = 2")
    assert tick(q, minutes=1) == Counter(created=1)  # completada: libera el tope


CLOSERS = {
    "ACCEPTED": "status = 'ACCEPTED', accepted_at = sent_at",
    "REJECTED": "status = 'REJECTED', rejected_at = sent_at, rejection_reason = 'Precio'",
    "EXPIRED": "status = 'EXPIRED'",
    "CANCELLED": "status = 'CANCELLED', cancelled_at = sent_at",
    "time": "valid_until = sent_at + interval '48:01:30'",  # vence sin que nadie la marque aún
}


@pytest.mark.parametrize("closer", [*CLOSERS, "revised"])  # revisar: `CANCELLED` y otra fila
def test_every_way_out_closes_both_steps_and_cancels_their_untouched_tasks(
    q: NS, migrator: DB, closer: str
) -> None:
    migrator.execute(ON)
    quote = sent(q, valid=72, opportunity_id=deal(q, q.ana))
    assert tick(q, hours=48) == Counter(step2_created=1)  # 48 h: ya en la ventana
    other = sent(q, ago=48)  # el paso 1 de otra, que una persona cambia
    assert tick(q, minutes=1) == Counter(created=1)
    migrator.execute("UPDATE tasks SET version = 2 WHERE quote_id = %s", [other])
    migrator.execute(f"UPDATE quotes SET {CLOSERS.get(closer, 'version = version')}"  # noqa: S608
                     " WHERE id IN (%s, %s)", [quote, other])  # fmt: skip
    if closer == "revised":  # como `revise_quote`: cancela y abre la siguiente, en borrador
        with tenant_scope(ctx(q.a)):
            for old in Quote.objects.filter(pk__in=[quote, other]):
                Quote.objects.filter(pk=old.pk).update(status="CANCELLED", cancelled_at=TXN_NOW)
                Quote.objects.create(number=old.number, revision=2, contact_id=old.contact_id,
                                     price_list_id=old.price_list_id, currency=old.currency,
                                     tax_rate=old.tax_rate, opportunity_id=old.opportunity_id,
                                     created_by_user_id=old.created_by_user_id)  # fmt: skip
    before = migrator.execute(FINGERPRINT).fetchone()
    assert tick(q, minutes=1) == Counter(closed=2)
    assert migrator.execute(FINGERPRINT).fetchone() == before
    assert [r[4:6] for r in runs(migrator)] == [("CLOSED", "RESOLVED")] * 2
    rows = {row[5]: row[10:] for row in migrator.execute(TASKS).fetchall()}
    assert rows == {quote: ("CANCELLED", "La cotización ya no espera respuesta"),
                    other: ("PENDING", None)}  # fmt: skip
    assert tick(q, days=1) == Counter()  # la revisión nueva es un borrador: nada


def test_on_creates_the_fixed_tasks_once_and_off_retires_and_rearms_from_the_retire(
    q: NS, migrator: DB, monkeypatch: MP
) -> None:
    migrator.execute(ON)
    opportunity = deal(q, q.sam)
    quote = sent(q, by=q.vera, valid=120, opportunity_id=opportunity)
    before = migrator.execute(FINGERPRINT).fetchone()
    assert tick(q, hours=48) == Counter(created=1)
    assert tick(q, hours=48) == Counter(step2_created=1)
    assert tick(q, minutes=1) == Counter()
    first, second = migrator.execute(TASKS).fetchall()
    assert first[:9] == ("QUOTE", "MEDIUM", "AUTOMATION", BASE + 48 * H, None, quote,
                         q.ids["plain"], opportunity, q.sam.pk)  # fmt: skip
    assert first[9].startswith("Dar seguimiento") and second[9].endswith("vence pronto")
    assert second[3] == BASE + 96 * H and [r[7] != [] for r in runs(migrator)] == [True, True]
    migrator.execute("UPDATE automation_rules SET mode = 'OFF', simulate_since = NULL"
                     " WHERE key = 'quote.no_response'")  # fmt: skip
    assert tick(q, minutes=1) == Counter(retired=2)
    assert {t[10:] for t in migrator.execute(TASKS).fetchall()} == {
        ("CANCELLED", "La automatización cambió")
    }
    assert migrator.execute(FINGERPRINT).fetchone() == before
    migrator.execute("UPDATE automation_rules SET mode = 'SIMULATE', simulate_since = now()"
                     " WHERE key = 'quote.no_response'")  # fmt: skip
    retired_at = q.clock[0]
    assert tick(q, minutes=1) == Counter(step2_simulated=1)  # sigue en la ventana
    assert runs(migrator)[-1][2] == retired_at  # un episodio nuevo, desde la retirada
    monkeypatch.setattr(
        quote_rule, "recipients", lambda *_: [q.bea.pk]
    )  # bea, sin membresía activa
    migrator.execute(ON)
    migrator.execute(SUSPEND, ["SUSPENDED", q.m["bea"]])
    assert tick(q, minutes=1) == Counter(step2_failed=1)
    assert runs(migrator)[-1][3:6] == ("ON", "FAILED", "MEMBER_INACTIVE")


def test_two_passes_or_no_lock_leave_one_run_and_one_task_per_quote(
    q: NS, migrator: DB, monkeypatch: MP
) -> None:
    migrator.execute(ON)
    quotes = {sent(q, ago=48) for _ in range(3)}
    q.clock[0] += dt.timedelta(minutes=1)
    for lock in (None, lambda run: f"t:{threading.get_ident()}"):  # con y sin candado de pasada
        if lock is not None:
            monkeypatch.setattr(QuotePass, "lock", lock)
            quotes |= {sent(q, ago=48) for _ in range(3)}
        start, results = threading.Barrier(2), list[Any]([None, None])
        threads(*(lambda i=i, r=results, s=start: evaluate_in(q, r, i, s) for i in range(2)))
        assert sum(r.get("created", 0) for r in results) == 3
    made = migrator.execute("SELECT quote_id, count(*) FROM tasks GROUP BY 1").fetchall()
    assert {row[0] for row in made} == quotes and {row[1] for row in made} == {1}
    assert sorted(r[1] for r in runs(migrator)) == sorted(quotes)


def test_the_claim_rereads_the_quote_and_a_retry_that_no_longer_applies_goes_behind(
    q: NS, migrator: DB
) -> None:
    run = QuotePass(TenantContext(q.a, "celery"), q.qrule, "SIMULATE", 1, defaults(KEY), q.clock[0])
    ended, retired, late = sent(q, ago=60, valid=60), sent(q, ago=60), sent(q, ago=60, valid=70)
    put_run = (
        "INSERT INTO automation_runs (organization_id, rule_id, rule_version, rule_key,"
        " subject_type, subject_id, episode_at, step, mode, status, reason, updated_at, closed_at)"
        " VALUES (%s, %s, 1, %s, 'quote', %s, %s, 1, 'SIMULATE', %s, %s, %s, %s) RETURNING id"
    )
    an_hour_ago = q.clock[0] - H  # retirada hace una hora: el episodio nuevo aún no cumple 48 h
    migrator.execute(put_run, [q.a, q.qrule, KEY, retired, BASE - 60 * H, "CLOSED", "RULE_CHANGED",
                               an_hour_ago, an_hour_ago])  # fmt: skip
    stale = migrator.execute(put_run, [q.a, q.qrule, KEY, late, BASE - 60 * H, "SKIPPED",
                                       "CAPPED", an_hour_ago, None]).fetchone()  # fmt: skip
    with sweep._pass_lock(run.ctx, run.lock()):
        assert run.claim(ended, None, Counter(), 1) == "skipped"  # vence justo ahora
        assert run.claim(ended, None, Counter(), 2) == "skipped"
        assert run.claim(retired, None, Counter(), 1) == "skipped"
        assert run.claim(late, stale[0] if stale else None, Counter(), 1) == "skipped"  # ventana
    assert {r[1]: r[4] for r in runs(migrator)} == {retired: "CLOSED", late: "SKIPPED"}
    moved = migrator.execute("SELECT updated_at FROM automation_runs WHERE subject_id = %s", [late])
    assert moved.fetchone() == (q.clock[0],)  # detrás de los demás reintentos
    assert tick(q) == Counter(step2_simulated=1)  # `retired` ni se elige hasta sus 48 h
    assert tick(q, hours=47) == Counter(closed=2, simulated=1)  # `late` venció; `retired`, ya


def test_the_unanswered_lock_key_is_unchanged_and_the_quote_rule_has_its_own(q: NS) -> None:
    system = TenantContext(q.a, "celery")
    one = sweep.Pass(system, q.rule, "SIMULATE", 1, {}, BASE)
    two = QuotePass(system, q.qrule, "SIMULATE", 1, {}, BASE)
    assert one.lock() == sweep._lock_key(system) == f"automations:{q.a}:conversation.unanswered"
    assert two.lock() == f"automations:{q.a}:quote.no_response"


def test_a_dead_quote_run_is_purged_only_once_its_quote_no_longer_waits(
    q: NS, migrator: DB
) -> None:
    waiting, answered = sent(q), sent(q)
    migrator.execute(f"UPDATE quotes SET {CLOSERS['ACCEPTED']} WHERE id = %s", [answered])  # noqa: S608
    kept, gone = (put(migrator, q.a, q.rule, "DEAD", subject_type="quote", subject=subject)
                  for subject in (waiting, answered))  # fmt: skip
    assert retention.purge_batch(TenantContext(q.a, "celery"), 10) == 1
    assert kept in ids(migrator) and gone not in ids(migrator)
