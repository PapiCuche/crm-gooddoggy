"""F11-10 (#1185; D-F11-07): la purga de 180 días de `automation_runs` con PostgreSQL real y
`crm_app`: solo `CLOSED` o `DEAD` viejas de la organización de su scope, el borde exacto, tandas,
repetición, auditoría con conteos, el `DELETE` directo, una fila bloqueada, el interruptor global
y las `DEAD` de un episodio que sigue abierto. Datos ficticios."""

import json
import time
from collections import Counter
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.automations import retention, tasks
from apps.tasks.models import Task
from core.tenancy.context import TenantContext
from core.tenancy.scope import tenant_scope
from tests.logs import log_text
from tests.test_automations_foundation import as_app, refused
from tests.test_automations_sweep import ON, answer, rule, tasks_, tick, w, waiting
from tests.test_contacts_api import crm
from tests.test_conversations_awaiting_reply import app_conninfo
from tests.test_memberships import ctx

__all__ = ["crm", "w"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
type DB = psycopg.Connection[Any]
AGO = "now() - make_interval(days => {})"
PUT = (
    "INSERT INTO automation_runs (organization_id, rule_id, rule_version, rule_key, subject_type,"
    " subject_id, episode_at, step, mode, status, attempts, created_at, updated_at, closed_at)"
    " VALUES (%(org)s, %(rule)s, 1, 'conversation.unanswered', %(type)s, %(subject)s,"
    " coalesce(%(episode)s, now()), 1, %(mode)s, %(status)s, %(attempts)s, {c}, {u}, {k})"
    " RETURNING id"
)
AUDIT = (
    "SELECT organization_id, actor_type, actor_id, entity_type, entity_id, changes, metadata"
    " FROM audit_logs WHERE action = 'automation.runs_purged' ORDER BY occurred_at, id"
)


def put(db: Any, org: UUID, rule_id: UUID, status: str, days: int = 200, **kw: Any) -> UUID:
    """Una ejecución con sus fechas a `days` días (o `updated`/`closed`); `db` puede ser el
    migrador o un cursor de `crm_app`."""
    updated = kw.pop("updated", days)
    closed = kw.pop("closed", updated if status == "CLOSED" else None)
    stamp = {"c": AGO.format(days), "u": AGO.format(updated),
             "k": "NULL" if closed is None else AGO.format(closed)}  # fmt: skip
    args = {"org": org, "rule": rule_id, "subject": kw.get("subject") or uuid4(),
            "episode": kw.get("episode"), "mode": kw.get("mode", "SIMULATE"), "status": status,
            "attempts": 3 if status == "DEAD" else 0,
            "type": kw.get("subject_type", "conversation")}  # fmt: skip
    found = db.execute(PUT.format(**stamp), args).fetchone()
    return found[0]  # type: ignore[no-any-return]


def ids(migrator: DB) -> set[UUID]:
    return {row[0] for row in migrator.execute("SELECT id FROM automation_runs").fetchall()}


def audits(migrator: DB) -> list[tuple[Any, ...]]:
    return migrator.execute(AUDIT).fetchall()


def system(org: UUID) -> TenantContext:
    return TenantContext(org, "celery")


@pytest.fixture
def two(orgs: dict[str, Any], migrator: DB) -> dict[str, Any]:
    return {org: (orgs[org], rule(migrator, orgs[org])) for org in ("A", "B")}


def test_only_old_closed_and_dead_of_its_own_organization_go(
    two: dict[str, Any], migrator: DB
) -> None:
    (a, ra), (b, rb) = two["A"], two["B"]
    gone = {put(migrator, a, ra, "CLOSED"), put(migrator, a, ra, "DEAD")}
    gone.add(put(migrator, a, ra, "DEAD", subject_type="quote"))  # F11-09: sin cotización vigente
    kept = {put(migrator, a, ra, status) for status in ("DONE", "SKIPPED", "FAILED")}
    kept |= {
        put(migrator, a, ra, "CLOSED", updated=10),  # creada hace 200 días, cerrada hace 10
        put(migrator, a, ra, "CLOSED", updated=200, closed=10),
        put(migrator, a, ra, "DEAD", updated=10),  # muerta hace 10
        put(migrator, a, ra, "CLOSED", days=179, updated=300, closed=300),  # creada hace 179
    }
    theirs = put(migrator, b, rb, "CLOSED")
    assert retention.purge_batch(system(a), 100) == 3  # la pasada de A no toca B
    assert ids(migrator) == kept | {theirs} and not gone & ids(migrator)
    assert [(row[0], row[6]["deleted"]) for row in audits(migrator)] == [(a, 3)]
    assert retention.purge() == Counter(organizations=2, deleted=1, capped=0, failed=0, timeout=0)
    assert ids(migrator) == kept
    assert [(row[0], row[6]["deleted"]) for row in audits(migrator)] == [(a, 3), (b, 1)]


def test_exactly_180_days_stays_and_one_microsecond_more_goes(two: dict[str, Any]) -> None:
    a, ra = two["A"]
    exact, older = "now() - interval '4320 hours'", "now() - interval '4320 hours 1 microsecond'"
    with tenant_scope(ctx(a)), connection.cursor() as cursor:  # un solo `now()`
        made = {}
        for name, when in (("exact", exact), ("older", older)):
            sql = PUT.format(c=when, u=when, k=when)
            cursor.execute(sql, {"org": a, "rule": ra, "subject": uuid4(), "episode": None,
                                 "mode": "ON", "status": "CLOSED", "attempts": 0,
                                 "type": "conversation"})  # fmt: skip
            made[name] = cursor.fetchone()[0]
        assert retention.purge_batch(ctx(a), 10) == 1
        cursor.execute(
            "SELECT current_setting('lock_timeout'), current_setting('statement_timeout')"
        )
        assert cursor.fetchone() == ("5s", "30s")  # en la transacción de la tanda
        with pytest.raises(DatabaseError) as raised, transaction.atomic():
            cursor.execute("DELETE FROM automation_runs WHERE id = %s", [made["exact"]])
        assert raised.value.__cause__.diag.constraint_name == "automation_runs_retention"  # type: ignore[union-attr]
        cursor.execute("SELECT id FROM automation_runs")
        assert cursor.fetchall() == [(made["exact"],)]
    assert as_app(a, "SELECT current_setting('lock_timeout')") == [("0",)]  # solo esa transacción


def test_batches_cap_a_pass_and_a_rerun_is_idempotent(
    two: dict[str, Any], migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    (a, ra), (b, _) = two["A"], two["B"]
    subjects = [uuid4() for _ in range(5)]
    for n, subject in enumerate(subjects):  # la más nueva, `DEAD`, va en la última tanda
        put(migrator, a, ra, "DEAD" if n == 4 else "CLOSED", days=205 - n, subject=subject)
    monkeypatch.setattr(retention, "BATCH", 2)
    monkeypatch.setattr(retention, "MAX_BATCHES", 2)
    assert retention.purge() == Counter(organizations=2, deleted=4, capped=1, failed=0, timeout=0)
    assert retention.purge()["deleted"] == 1
    assert retention.purge() == Counter(organizations=2, deleted=0, capped=0, failed=0, timeout=0)
    assert ids(migrator) == set()
    found = audits(migrator)
    assert [row[6] for row in found] == [
        {"deleted": 2, "closed": 2, "dead": 0, "retention_days": 180},
        {"deleted": 2, "closed": 2, "dead": 0, "retention_days": 180},
        {"deleted": 1, "closed": 0, "dead": 1, "retention_days": 180},
    ]  # una fila por tanda; repetir sin nada que borrar no audita
    assert [row[:6] for row in found] == [(a, "SYSTEM", None, "organization", a, {})] * 3
    text = json.dumps([[str(value) for value in row] for row in found])
    assert not any(str(subject) in text for subject in subjects) and str(b) not in text


def test_the_deadline_is_checked_between_batches_too(
    two: dict[str, Any], migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    for org, rule_id in two.values():
        for _ in range(3):
            put(migrator, org, rule_id, "CLOSED")
    monkeypatch.setattr(retention, "BATCH", 2)
    monkeypatch.setattr(retention, "RUN_SECONDS", -1)  # ya pasó: una tanda y se para
    assert retention.purge() == Counter(organizations=1, deleted=2, capped=0, failed=0, timeout=1)
    assert len(ids(migrator)) == 4


def test_crm_app_deletes_only_what_the_rule_allows_and_never_unaudited(
    two: dict[str, Any], migrator: DB
) -> None:
    (a, ra), (b, rb) = two["A"], two["B"]
    eligible = put(migrator, a, ra, "CLOSED")
    put(migrator, a, ra, "DONE")  # abierta: toda la sentencia falla
    assert refused(a, "DELETE FROM automation_runs") == "automation_runs_retention"
    young = put(migrator, a, ra, "CLOSED", days=10)
    rewrite = "UPDATE automation_runs SET updated_at = now() - interval '1 year'"
    as_app(a, rewrite + ", closed_at = now() - interval '1 year' WHERE id = %s", [young])
    assert refused(a, "DELETE FROM automation_runs WHERE id = %s", [young]) == (
        "automation_runs_retention"  # `created_at` no se puede reescribir
    )
    assert (
        refused(a, "UPDATE automation_runs SET created_at = now() - interval '1 year'") == "42501"
    )
    theirs = put(migrator, b, rb, "CLOSED")
    assert as_app(a, "DELETE FROM automation_runs WHERE id = %s", [theirs]) == 0  # RLS
    assert refused(a, "TRUNCATE automation_runs") == "42501"
    assert audits(migrator) == []
    assert as_app(a, "DELETE FROM automation_runs WHERE id = %s", [eligible]) == 1  # el camino
    assert [(row[0], row[6]["deleted"]) for row in audits(migrator)] == [(a, 1)]
    assert theirs in ids(migrator) and eligible not in ids(migrator)
    definers = migrator.execute(
        "SELECT proname, prosecdef FROM pg_proc WHERE proname LIKE 'automation_runs_%%' ORDER BY 1"
    ).fetchall()
    assert definers == [("automation_runs_purged", False), ("automation_runs_retention", False)]


def test_a_locked_row_is_skipped_not_waited_for(two: dict[str, Any], migrator: DB) -> None:
    a, ra = two["A"]
    busy = put(migrator, a, ra, "DEAD")
    put(migrator, a, ra, "DEAD")
    with psycopg.connect(app_conninfo()) as other, other.transaction():
        other.execute("SELECT set_config('app.tenant_id', %s, true)", [str(a)])
        other.execute("SELECT 1 FROM automation_runs WHERE id = %s FOR UPDATE", [busy])
        started = time.monotonic()
        assert retention.purge_batch(system(a), 10) == 1
        assert time.monotonic() - started < 4  # ni `lock_timeout`
    assert ids(migrator) == {busy}  # la otra se fue


def test_switched_off_it_touches_no_database(
    two: dict[str, Any], migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, ra = two["A"]
    old = put(migrator, a, ra, "CLOSED")
    monkeypatch.setattr(settings, "AUTOMATIONS_ENABLED", False)
    with CaptureQueriesContext(connection) as queries:
        assert tasks.purge_runs.run.__wrapped__()["deleted"] == 0
    assert len(queries.captured_queries) == 0
    tasks.purge_runs()
    assert ids(migrator) == {old} and audits(migrator) == []
    assert (
        settings.CELERY_BEAT_SCHEDULE["automations.purge_runs"]["task"] == "automations.purge_runs"
    )


def test_a_failing_organization_does_not_stop_the_others(
    two: dict[str, Any], migrator: DB, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    (a, ra), (b, rb) = two["A"], two["B"]
    mine, theirs = put(migrator, a, ra, "CLOSED"), put(migrator, b, rb, "CLOSED")
    real = retention.purge_batch

    def broken(ctx: TenantContext, limit: int) -> int:
        if ctx.organization_id == a:
            raise DatabaseError("Cliente ficticio 12345678")
        return real(ctx, limit)

    monkeypatch.setattr(retention, "purge_batch", broken)
    assert retention.purge() == Counter(organizations=2, deleted=1, capped=0, failed=1, timeout=0)
    assert ids(migrator) == {mine} and theirs not in ids(migrator)
    assert "automations.purge_failed" in log_text(caplog) and "12345678" not in log_text(caplog)


def test_a_dead_run_of_a_still_waiting_episode_stays_and_rearms_nothing(
    w: Any, migrator: DB
) -> None:
    migrator.execute(ON)
    same = waiting(w, assigned_user_id=w.vera.pk)
    newer = waiting(w, assigned_user_id=w.vera.pk)
    done = waiting(w, assigned_user_id=w.vera.pk)
    answer(w, done)  # ya no espera
    episode = "SELECT awaiting_reply_since FROM conversations WHERE id = %s"
    at = {c: migrator.execute(episode, [c]).fetchone()[0] for c in (same, newer)}  # type: ignore[index]
    kept = put(migrator, w.a, w.rule, "DEAD", mode="ON", subject=same, episode=at[same])
    put(
        migrator,
        w.a,
        w.rule,
        "DEAD",
        mode="ON",
        subject=newer,
        episode=at[newer].replace(year=2025),
    )
    put(migrator, w.a, w.rule, "DEAD", mode="ON", subject=done, episode=at[same])
    assert retention.purge()["deleted"] == 2
    assert ids(migrator) == {kept}
    assert tick(w) == Counter(created=1)  # solo el episodio nuevo
    assert {row[5] for row in tasks_(migrator)} == {newer}


def test_tasks_of_a_purged_run_stay(w: Any, migrator: DB) -> None:
    migrator.execute(ON)
    convo = waiting(w, assigned_user_id=w.vera.pk)
    assert tick(w) == Counter(created=1)
    answer(w, convo)
    assert tick(w) == Counter(closed=1)
    migrator.execute(  # el barrido cerró con su reloj (2030): fechas de hace 200 días
        "UPDATE automation_runs SET created_at = now() - interval '200 days',"
        " updated_at = now() - interval '200 days', closed_at = now() - interval '200 days'"
    )
    [(task, *_)] = tasks_(migrator)
    assert retention.purge()["deleted"] == 1
    assert ids(migrator) == set()
    with tenant_scope(ctx(w.a)):
        assert Task.objects.filter(pk=task).exists()
