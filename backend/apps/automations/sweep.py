"""El barrido de «Conversación sin respuesta», paso 1 (F11-05a y F11-05b; ADR-049 §3, §5-§7),
como `SYSTEM` bajo RLS: cierra, reintenta y reclama, en horario; cada sujeto en su transacción,
releída su fila y otra vez los interruptores. Una pasada por organización y regla a la vez: candado
consultivo de sesión durante toda la pasada. `episode_at` = el mayor entre `awaiting_reply_since` y
el último `closed_at`: con `automation_runs_open_uq`, los casos a) y b) no abren otra ejecución.
`SIMULATE` no crea tareas; `ON` crea las del reclamo en su transacción y el cierre las cancela si
nadie las cambió. Con la regla en `OFF`, sus ejecuciones abiertas se cierran (`RULE_CHANGED`).
Horario en la zona de la organización (`Organization.timezone`, F11-11), leída una vez por pasada.

El escalado, paso 2 (F11-06, D-F11-03/04): `escalate_after_minutes` después de que el paso 1 quedó
en `DONE` (su `updated_at`, el reloj de esa pasada; solo lo mueve hacia delante un cierre que
falla, `BEHIND`, y eso solo atrasa el escalado), si la conversación espera sin cortes desde antes de
ese paso 1 (`awaiting_reply_since <= updated_at`), en el mismo modo y episodio, con los mismos
cierre, topes, reintentos e interruptores; a los supervisores del equipo o a `conversations.assign`,
sin quien recibió el paso 1.

F11-09: `Pass` es también la regla (clave, sujeto, consultas, cierre y reclamo); la regla
«Cotización enviada sin respuesta» (`quote_rule.QuotePass`) reutiliza el candado, la transacción
por sujeto, el registro, los fallos, el cierre, la retirada en `OFF` y los topes de pasada."""

import datetime as dt
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from typing import Any, ClassVar
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ObjectDoesNotExist
from django.db import connections

from apps.access.catalog import Scope
from apps.access.scopes import policy_for
from apps.access.selectors import AccessDenied, holders, member_context
from apps.automations import params as schema
from apps.automations.commands import runnable
from apps.automations.models import AutomationRule, Mode
from apps.conversations.models import Conversation
from apps.organizations.models import Organization, TeamMember
from apps.tasks.automation import cancel_automation_task, create_automation_task
from core.observability.logging import get_logger
from core.tenancy.context import ActorType, TenantContext
from core.tenancy.scope import require_scope, tenant_scope

logger = get_logger(__name__)
KEY = schema.CONVERSATION_UNANSWERED
MAX_PER_PASS, RUN_SECONDS = 100, 60.0  # por pasada, organización y regla (§6)
USER = "membership__user_id"
LOCK, UNLOCK = (f"SELECT pg_{verb}(hashtextextended(%s, 0))"
                for verb in ("try_advisory_lock", "advisory_unlock"))  # fmt: skip
HOLDS = (  # ¿esta sesión aún tiene el candado de la pasada? (una conexión nueva, no)
    "SELECT EXISTS (SELECT 1 FROM pg_locks l WHERE l.locktype = 'advisory' AND l.granted"
    " AND l.pid = pg_backend_pid() AND l.objsubid = 1 AND l.classid = ((k >> 32) & 4294967295)::oid"
    " AND l.objid = (k & 4294967295)::oid) FROM hashtextextended(%s, 0) k"
)
OPEN, MANY_OPEN = ["DONE", "SKIPPED", "FAILED", "DEAD"], 10_000
CANDIDATES = (  # esperan desde antes del corte, sin ejecución abierta en este modo
    "SELECT c.id, greatest(c.awaiting_reply_since, (SELECT max(r.closed_at) FROM automation_runs r"
    " WHERE r.organization_id = c.organization_id AND r.rule_id = %(rule)s"
    " AND r.subject_id = c.id AND r.step = 1)) FROM conversations c"
    " WHERE c.organization_id = %(org)s AND c.awaiting_reply_since IS NOT NULL"
    " AND c.awaiting_reply_since <= %(cutoff)s AND NOT EXISTS (SELECT 1 FROM automation_runs r"
    " WHERE r.organization_id = c.organization_id AND r.rule_id = %(rule)s"
    " AND r.subject_id = c.id AND r.step = 1 AND (r.mode = %(mode)s AND r.status <> 'CLOSED'"
    " OR r.closed_at > %(cutoff)s)) ORDER BY c.awaiting_reply_since, c.id LIMIT %(limit)s"
)
SUBJECT = (  # las ejecuciones abiertas de los dos pasos y su conversación (cualquier modo)
    "SELECT r.id, c.id, r.step FROM automation_runs r JOIN conversations c ON c.organization_id ="
    " r.organization_id AND c.id = r.subject_id WHERE r.organization_id = %(org)s"
    " AND r.rule_id = %(rule)s"
)
CLOSABLE = SUBJECT + (
    " AND r.status <> 'CLOSED' AND c.awaiting_reply_since IS NULL ORDER BY r.updated_at, r.id"
    " LIMIT %(limit)s"
)
BACKOFF = (  # §6: `FAILED`, solo pasados `2^attempts` minutos; un paso 2 sin nadie, cada escalado
    " AND r.mode = %(mode)s AND (r.status = 'SKIPPED' AND (r.step = 1 OR r.reason <> 'NO_RECIPIENT'"
    " OR r.updated_at <= %(escalate)s) OR r.status = 'FAILED'"
    " AND r.updated_at <= %(now)s - make_interval(mins => (2 ^ r.attempts)::int))"
)
RETRIES = (
    SUBJECT
    + BACKOFF
    + (  # usa `automation_runs_retry_idx` (0003)
        " AND r.status IN ('SKIPPED', 'FAILED') AND c.awaiting_reply_since IS NOT NULL"
        " ORDER BY r.updated_at, r.id LIMIT %(limit)s"
    )
)
ESCALATIONS = (  # F11-06: un paso 1 `DONE` de este modo desde antes del corte del escalado, sin
    # paso 2 abierto ni de su episodio, con una espera sin cortes desde ese paso 1 (no una que
    # volvió a empezar después); `updated_at` es el reloj de la pasada que lo dejó en `DONE`
    "SELECT r.subject_id, r.episode_at FROM automation_runs r JOIN conversations c"
    " ON c.organization_id = r.organization_id AND c.id = r.subject_id"
    " WHERE r.organization_id = %(org)s AND r.rule_id = %(rule)s AND r.step = 1"
    " AND r.mode = %(mode)s AND r.status = 'DONE' AND r.updated_at <= %(escalate)s"
    " AND c.awaiting_reply_since <= r.updated_at AND NOT EXISTS (SELECT 1 FROM automation_runs e"
    " WHERE e.organization_id = r.organization_id AND e.rule_id = r.rule_id"
    " AND e.subject_id = r.subject_id AND e.step = 2 AND e.mode = r.mode"
    " AND (e.status <> 'CLOSED' OR e.episode_at = r.episode_at))"
    " ORDER BY r.updated_at, r.id LIMIT %(limit)s"
)
STEP_ONE = (  # el paso 1 abierto y `DONE` del sujeto en este modo (uno, `automation_runs_open_uq`)
    "SELECT recipients, updated_at, episode_at FROM automation_runs WHERE organization_id ="
    " %(org)s AND rule_id = %(rule)s AND subject_id = %(subject)s AND step = 1"
    " AND mode = %(mode)s AND status = 'DONE'"
)
RETIRE = (  # regla en `OFF`: todas sus ejecuciones abiertas, de los dos pasos
    "SELECT id, subject_id FROM automation_runs WHERE organization_id = %(org)s"
    " AND rule_id = %(rule)s AND status <> 'CLOSED' ORDER BY updated_at, id LIMIT %(limit)s"
)
COUNT_OPEN = (  # acotado: como mucho `MANY_OPEN + 1` filas del índice parcial
    "SELECT count(*) FROM (SELECT 1 FROM automation_runs WHERE organization_id = %(org)s"
    " AND rule_id = %(rule)s AND status <> 'CLOSED' LIMIT %(many)s + 1) o"
)
OPEN_PER_USER = {  # SIMULATE: ejecuciones `DONE`; ON: tareas automáticas abiertas (de conversación)
    "SIMULATE": "SELECT u, count(*) FROM automation_runs r, unnest(r.recipients) u WHERE"
    " r.organization_id = %(org)s AND r.rule_id = %(rule)s AND r.mode = %(mode)s"
    " AND r.status = 'DONE' GROUP BY u",
    "ON": "SELECT assigned_user_id, count(*) FROM tasks WHERE organization_id = %(org)s"
    " AND source = 'AUTOMATION' AND conversation_id IS NOT NULL AND deleted_at IS NULL"
    " AND status IN ('PENDING', 'IN_PROGRESS') GROUP BY 1",
}
LAST_CLOSED = (
    "SELECT max(closed_at) FROM automation_runs WHERE organization_id = %(org)s"
    " AND rule_id = %(rule)s AND subject_id = %(subject)s AND step = 1"
)
CLAIM = (
    "INSERT INTO automation_runs (organization_id, rule_id, rule_version, rule_key, subject_type,"
    " subject_id, episode_at, step, mode, status, reason, recipients, attempts, updated_at)"
    " VALUES (%(org)s, %(rule)s, %(version)s, %(key)s, %(type)s, %(subject)s, %(episode)s,"
    " %(step)s, %(mode)s, %(status)s, %(reason)s, %(recipients)s, %(attempts)s, %(now)s)"
    " ON CONFLICT DO NOTHING RETURNING id"
)
LOCK_RUN = (
    "SELECT status, recipients, mode, task_ids FROM automation_runs WHERE id = %s"
    " AND status = ANY(%s) FOR UPDATE SKIP LOCKED"
)
BY_ID = "SELECT 1 FROM automation_runs r WHERE r.id = %(id)s"
LOCK_RETRY = BY_ID + BACKOFF + " FOR UPDATE SKIP LOCKED"
RETRY = (
    "UPDATE automation_runs SET status = %(status)s, reason = %(reason)s, recipients ="
    " %(recipients)s, rule_version = %(version)s, updated_at = %(now)s WHERE id = %(id)s"
)
TASKS = "UPDATE automation_runs SET task_ids = %s WHERE id = %s"
CLOSE = (
    "UPDATE automation_runs SET status = 'CLOSED', reason = %(reason)s, closed_at = %(now)s,"
    " updated_at = %(now)s WHERE id = %(id)s"
)
FAIL = (
    "UPDATE automation_runs SET attempts = attempts + 1, status = CASE WHEN attempts + 1 >= 3"
    " THEN 'DEAD' ELSE 'FAILED' END, reason = %(reason)s, updated_at = %(now)s"  # §6
    " WHERE id = %(id)s AND status IN ('FAILED', 'SKIPPED') RETURNING status"
)
BEHIND = (  # un cierre que falla pasa detrás de los demás: no los deja sin turno
    "UPDATE automation_runs SET updated_at = %(now)s WHERE id = %(id)s AND status <> 'CLOSED'"
)
STORM = (
    "SELECT count(*) FROM automation_runs WHERE organization_id = %(org)s AND rule_id = %(rule)s"
    " AND created_at >= now() - interval '170 seconds'"  # unas tres pasadas de 60 s
)


STEPS = {"claim": 1, "escalate": 2}  # los trabajos que reclaman, por paso
KINDS = {step: kind for kind, step in STEPS.items()}


class Stopped(Exception):  # noqa: N818 — pausa, interruptor global o la regla cambió
    """La pasada se detiene en el siguiente sujeto."""


@dataclass(frozen=True)
class Pass:
    """Una pasada de «Conversación sin respuesta»; otra regla la extiende (F11-09)."""

    key: ClassVar[str] = KEY
    subject: ClassVar[str] = "conversation"
    ctx: TenantContext
    rule: UUID
    mode: str
    version: int
    params: dict[str, Any]
    now: dt.datetime  # el reloj de la base al empezar la pasada
    zone: ZoneInfo | None = None  # la de la organización (`local_zone`); sin zona, fuera de horario

    def sql(self, **more: Any) -> dict[str, Any]:
        cutoff = self.now - dt.timedelta(minutes=self.params["first_after_minutes"])
        escalate = self.now - dt.timedelta(minutes=self.params["escalate_after_minutes"])
        return {"org": self.ctx.organization_id, "rule": self.rule, "mode": self.mode,
                "version": self.version, "key": self.key, "now": self.now, "cutoff": cutoff,
                "escalate": escalate, "step": 1, "type": self.subject, **more}  # fmt: skip

    def lock(self) -> str:
        return _lock_key(self.ctx)  # el de siempre: workers viejos y nuevos se excluyen

    def queries(self) -> dict[str, str]:
        """Las consultas de la pasada, leídas al usarlas."""
        return {"ended": CLOSABLE, "retries": RETRIES, "second": ESCALATIONS,
                "first": CANDIDATES, "per_user": OPEN_PER_USER[self.mode]}  # fmt: skip

    def ended(self, tenant: TenantContext, subject: UUID) -> bool:
        """¿El episodio terminó? La conversación, releída, ya no espera (o ya no está)."""
        rows = Conversation.objects.using(require_scope(tenant)).filter(pk=subject)
        return not rows.filter(awaiting_reply_since__isnull=False).exists()

    def claim(self, subject: UUID, run_id: UUID | None, counts: Counter[UUID], step: int) -> str:
        return claim(self, subject, run_id, counts, step)


def _sql(ctx: TenantContext, sql: str, args: Any) -> list[tuple[Any, ...]]:
    with connections[require_scope(ctx)].cursor() as cursor:
        cursor.execute(sql, args)
        return cursor.fetchall() if cursor.description else []


def clock(ctx: TenantContext) -> dt.datetime:
    """`now()` de la base, una vez por pasada (las pruebas lo mueven)."""
    return _sql(ctx, "SELECT now()", [])[0][0]  # type: ignore[no-any-return]


def local_zone(ctx: TenantContext) -> ZoneInfo | None:
    """F11-11: la zona de la organización, una vez por organización y pasada. Si no está o no abre,
    `None`: ninguna regla queda en horario (falla cerrado) y un solo `ERROR`, sin el valor."""
    rows = Organization.objects.using(require_scope(ctx)).filter(pk=ctx.organization_id)
    try:
        return ZoneInfo(rows.values_list("timezone", flat=True).get())
    except ObjectDoesNotExist, ZoneInfoNotFoundError, ValueError, OSError:
        logger.error("automations.bad_timezone", organization_id=str(ctx.organization_id))
        return None


def in_hours(now: dt.datetime, zone: ZoneInfo | None, params: dict[str, Any]) -> bool:
    """¿`now` está en horario, en la hora local de `zone` (con DST)? Sin zona, no."""
    if zone is None:
        return False
    local = now.astimezone(zone)
    hhmm = f"{local:%H:%M}"
    return local.isoweekday() in params["days"] and params["opens_at"] <= hhmm < params["closes_at"]


def _sees(ctx: TenantContext, user: UUID, subject: Any, code: str = "conversations.view") -> bool:
    """`can()` de `code` sobre `subject` para ese miembro activo, con su alcance (OWN, TEAM)."""
    try:
        member = member_context(ctx, user)
    except AccessDenied:
        return False
    scopes = member.permissions.get(code) or frozenset()
    if Scope.ORGANIZATION in scopes:
        return True
    acting = replace(ctx, user_id=user, actor_type=ActorType.USER, actor_id=user)
    policy = policy_for(type(subject))
    return any(policy.allows(s, replace(member, tenant=acting), subject) for s in scopes if s)


def recipients(
    ctx: TenantContext, conversation: Conversation, limit: int, before: list[UUID] | None = None
) -> list[UUID]:
    """D-F11-04, E1: asignada, si no supervisores del equipo, si no `conversations.assign`; solo
    quien ve la conversación, por id, hasta `limit`. Con `before` (paso 2, §5): sin el camino de la
    persona asignada y sin nadie de `before` (quien recibió el paso 1)."""

    def seeing(users: list[UUID]) -> list[UUID]:
        found: list[UUID] = []
        for user in users:
            fits = len(found) < limit and user not in (before or ())
            found += [user] if fits and _sees(ctx, user, conversation) else []
        return found

    assigned = conversation.assigned_user_id if before is None else None
    if assigned and (mine := seeing([assigned])):
        return mine
    if conversation.assigned_team_id:
        team = TeamMember.objects.using(require_scope(ctx)).filter(
            team_id=conversation.assigned_team_id, team_role="SUPERVISOR", is_active=True
        )
        if found := seeing(list(team.order_by(USER).values_list(USER, flat=True))):
            return found
    return seeing([user for user, _ in holders(ctx, "conversations.assign")])


def _lock_key(ctx: TenantContext) -> str:
    return f"automations:{ctx.organization_id}:{KEY}"


@contextmanager
def _pass_lock(ctx: TenantContext, name: str | None = None) -> Iterator[bool]:
    """El candado consultivo de sesión de la pasada (§6), en la conexión `default`: dos pasadas a
    la vez, una reentrega o un beat solapado salen con `skipped_locked`. Se suelta al salir, también
    con un error; si no se puede soltar, se cierra la conexión (la base suelta sus candados)."""
    held, name = False, name or _lock_key(ctx)
    try:
        with tenant_scope(ctx) as tenant:
            held = _sql(tenant, LOCK, [name])[0][0] is True
        yield held
    finally:
        if held:
            db = connections["default"]
            with suppress(Exception), db.cursor() as cursor:
                cursor.execute(UNLOCK, [name])
                held = cursor.fetchone()[0] is not True
            if held:
                db.close()


@contextmanager
def _timed(ctx: TenantContext) -> Iterator[TenantContext]:
    """Una transacción con `lock_timeout` de 5 s: ninguna espera sin fin a una fila bloqueada."""
    with tenant_scope(ctx) as tenant:
        _sql(tenant, "SELECT set_config('lock_timeout', '5s', true)", [])
        yield tenant


@contextmanager
def _subject(run: Pass) -> Iterator[TenantContext]:
    """La transacción de un sujeto: `lock_timeout`, el candado de la pasada y, otra vez, los
    interruptores y la regla."""
    with _timed(run.ctx) as tenant:
        if not _sql(tenant, HOLDS, [run.lock()])[0][0]:
            raise Stopped  # otra conexión: otra pasada podría tenerlo ya
        if not any((r.pk, r.mode, r.version) == (run.rule, run.mode, run.version)
                   for r in runnable(tenant, off=True)):  # fmt: skip
            raise Stopped
        yield tenant


def close(
    run: Pass, subject: UUID, run_id: UUID, counts: Counter[UUID], reason: str = "RESOLVED"
) -> str:
    """Cierra la ejecución si su episodio terminó (`run.ended`, `RESOLVED`) o si la regla está en
    `OFF` (`RULE_CHANGED`), y cancela sus tareas abiertas que nadie cambió (versión 1)."""
    with _subject(run) as tenant:
        locked = _sql(tenant, LOCK_RUN, [run_id, OPEN])
        if not locked or reason == "RESOLVED" and not run.ended(tenant, subject):
            return "skipped"
        for task in locked[0][3]:  # solo en `ON` (CHECK `simulated_ck`)
            with suppress(ObjectDoesNotExist):  # borrada: no queda nada que cancelar
                cancel_automation_task(
                    tenant, task_id=task, version=1, rule_key=run.key, subject_id=subject,
                    reason=reason, run_id=run_id,
                )  # fmt: skip
        _sql(tenant, CLOSE, run.sql(id=run_id, reason=reason))
    if (locked[0][0], locked[0][2], run.mode) == ("DONE", Mode.SIMULATE, Mode.SIMULATE):
        counts.subtract(locked[0][1])  # en `ON` cuenta las tareas: lo recuenta la pasada siguiente
    return "closed" if reason == "RESOLVED" else "retired"


def claim(
    run: Pass, subject: UUID, run_id: UUID | None, counts: Counter[UUID], step: int = 1
) -> str:
    """Reclama o reintenta el aviso (paso 1) o el escalado (paso 2, F11-06) de una conversación
    que sigue esperando; en `ON`, con sus tareas en la misma transacción (si algo falla, no queda
    ninguna de las dos). El paso 2 sale del paso 1 `DONE` abierto de este modo, releído: su episodio
    y sin sus destinatarios, `escalate_after_minutes` después de que quedó en `DONE` y solo si la
    conversación espera desde antes (una espera que empezó después no escala)."""
    with _subject(run) as tenant:
        if run_id is not None and not _sql(tenant, LOCK_RETRY, run.sql(id=run_id)):
            return "skipped"
        rows = Conversation.objects.using(require_scope(tenant)).filter(pk=subject)
        conversation = rows.first()  # la fila de ahora, no la de la selección
        if conversation is None or (waiting := conversation.awaiting_reply_since) is None:
            return "skipped"
        before = None
        if step == 1:
            last = _sql(tenant, LAST_CLOSED, run.sql(subject=subject))[0][0]
            episode = max(waiting, last or waiting)
            early = episode > run.sql()["cutoff"]
        elif (found := _sql(tenant, STEP_ONE, run.sql(subject=subject))) and waiting <= found[0][1]:
            before, done_at, episode = found[0]
            early = done_at > run.sql()["escalate"]
        else:  # sin paso 1 `DONE` abierto, o la espera empezó después: no escala
            if run_id is not None:  # un reintento pasa detrás de los demás (no se queda el turno)
                _sql(tenant, BEHIND, run.sql(id=run_id))
            return "skipped"
        if run_id is None and early:
            return "skipped"
        chosen = recipients(tenant, conversation, run.params["max_recipients"], before)
        return record(run, tenant, subject, run_id, episode, chosen, counts, step)


def record(
    run: Pass, tenant: TenantContext, subject: UUID, run_id: UUID | None, episode: Any,
    chosen: list[UUID], counts: Counter[UUID], step: int,
) -> str:  # fmt: skip
    """En la transacción del sujeto: el tope por persona, la ejecución (reclamo `ON CONFLICT` o
    reintento) y, en `ON`, sus tareas."""
    kept = [user for user in chosen if counts[user] < run.params["max_open_per_user"]]
    reason = None if kept else "CAPPED" if chosen else "NO_RECIPIENT"
    state = "SKIPPED" if reason else "DONE"
    args = run.sql(subject=subject, episode=episode, status=state, reason=reason,
                   recipients=kept, attempts=0, id=run_id, step=step)  # fmt: skip
    if run_id is not None:
        _sql(tenant, RETRY, args)
    elif made := _sql(tenant, CLAIM, args):
        run_id = made[0][0]
    else:
        return "skipped"  # otra pasada ya la tiene (o una ejecución abierta)
    if run.mode == Mode.ON and kept:
        tasks = create_automation_task(
            tenant, rule_key=run.key, step=step, run_id=run_id, subject_id=subject,
            recipients=kept, due_at=run.now,
        )  # fmt: skip
        _sql(tenant, TASKS, [[task.pk for task in tasks], run_id])
    counts.update(kept)
    return (reason or ("created" if run.mode == Mode.ON else "simulated")).lower()


def fail(
    run: Pass, subject: UUID, run_id: UUID | None, episode: Any, error: Exception, step: int = 1
) -> str:
    """Anota el fallo en otra transacción: `FAILED` con `attempts + 1`, y `DEAD` al tercero."""
    cause = error.__cause__ or error
    reason = "LOCK_TIMEOUT" if getattr(cause, "sqlstate", None) == "55P03" else "DB_ERROR"
    if getattr(error, "field", None) == "assigned_user_id":  # `BadReference` de las tareas
        reason = "MEMBER_INACTIVE"
    org, kind = str(run.ctx.organization_id), type(error).__name__
    logger.warning("automations.subject_failed", organization_id=org, rule=run.key, error=kind)
    try:
        with _timed(run.ctx) as tenant:
            if run_id is None:
                _sql(tenant, CLAIM, run.sql(subject=subject, episode=episode, status="FAILED",
                                            reason=reason, recipients=[], attempts=1,
                                            step=step))  # fmt: skip
                return "failed"
            done = _sql(tenant, FAIL, run.sql(reason=reason, id=run_id))
    except Exception:  # noqa: BLE001 — el siguiente barrido lo vuelve a ver
        logger.error("automations.failure_not_recorded", organization_id=org, rule=run.key)
        return "failed"
    if done and done[0][0] == "DEAD":
        logger.error("automations.run_dead", organization_id=org, rule=run.key, reason=reason)
        return "dead"
    return "failed"


def unclosed(run: Pass, run_id: UUID, error: Exception) -> str:
    """Un cierre que falla (p. ej., una tarea bloqueada) no suma intentos: se cuenta, deja un
    `ERROR` y la ejecución pasa detrás de las demás; la pasada siguiente lo reintenta."""
    org = str(run.ctx.organization_id)
    logger.error("automations.close_failed", organization_id=org, rule=run.key,
                 error=type(error).__name__)  # fmt: skip
    with suppress(Exception), _timed(run.ctx) as tenant:
        _sql(tenant, BEHIND, run.sql(id=run_id))
    return "close_failed"


def _work(run: Pass, work: list[tuple[str, Any, UUID, Any]], counts: Counter[UUID]) -> Counter[str]:
    done: Counter[str] = Counter()
    started = time.monotonic()
    for kind, run_id, subject, episode in work:
        if time.monotonic() - started > RUN_SECONDS:
            done["timeout"] += 1
            break
        step = STEPS.get(kind)
        try:
            if step is not None:
                outcome = run.claim(subject, run_id, counts, step)
            else:
                outcome = close(run, subject, run_id, counts, kind)
        except Stopped:
            done["stopped"] += 1
            break
        except Exception as error:  # noqa: BLE001 — un sujeto no detiene el resto
            outcome = (
                fail(run, subject, run_id, episode, error, step)
                if step is not None
                else unclosed(run, run_id, error)
            )
        done[f"step2_{outcome}" if step == 2 else outcome] += 1
    return done


def _sweep(run: Pass) -> Counter[str]:
    """Cierres, reintentos, pasos 2 y pasos 1 nuevos (`run.queries()`), con topes (§6): los
    reintentos, como mucho la mitad; los pasos 2 y 1 se reparten el resto, primero los pasos 2."""
    sql = run.queries()
    with tenant_scope(run.ctx) as tenant:
        hours = in_hours(run.now, run.zone, run.params)
        ended = _sql(tenant, sql["ended"], run.sql(limit=MAX_PER_PASS))
        room = min(MAX_PER_PASS // 2, MAX_PER_PASS - len(ended))  # sitio a las nuevas
        retries = _sql(tenant, sql["retries"], run.sql(limit=room)) if hours and room > 0 else []
        budget = MAX_PER_PASS - len(retries)
        new = hours and budget > 0
        lifted = _sql(tenant, sql["second"], run.sql(limit=budget + 1)) if new else []
        left = budget - min(len(lifted), budget)
        fresh = _sql(tenant, sql["first"], run.sql(limit=left + 1)) if new else []
        many = _sql(tenant, COUNT_OPEN, run.sql(many=MANY_OPEN))[0][0] > MANY_OPEN
        some = ended or retries or lifted or fresh
        counts = Counter(dict(_sql(tenant, sql["per_user"], run.sql()) if some else []))
    if many:
        logger.warning("automations.many_open_runs", organization_id=str(run.ctx.organization_id),
                       rule=run.key, above=MANY_OPEN)  # fmt: skip
    work = [("RESOLVED", r, s, None) for r, s, _ in ended]
    work += [(KINDS[step], r, s, None) for r, s, step in retries]
    work += [("escalate", None, s, e) for s, e in lifted[:budget]]
    done = _work(run, work + [("claim", None, s, e) for s, e in fresh[:left]], counts)
    if len(lifted) > budget or len(fresh) > left:
        done["capped_pass"] += 1
        with tenant_scope(run.ctx) as tenant:
            made = _sql(tenant, STORM, run.sql())[0][0]
        if made >= 3 * MAX_PER_PASS:  # tres pasadas seguidas en el tope; nadie la apaga sola
            logger.error("automations.storm", organization_id=str(run.ctx.organization_id),
                         rule=run.key, runs=made)  # fmt: skip
    return done


def run_pass(
    ctx: TenantContext, rule: AutomationRule, now: dt.datetime, kind: type[Pass] = Pass,
    zone: ZoneInfo | None = None,
) -> Counter[str]:  # fmt: skip
    """Una pasada de la regla con el candado de sesión: en `SIMULATE` u `ON`, el barrido (en
    horario de `zone`); en `OFF`, cierra sus ejecuciones abiertas (`RULE_CHANGED`) y sus tareas."""
    params = schema.validate(kind.key, {**schema.defaults(kind.key), **rule.params})
    run = kind(ctx, rule.pk, rule.mode, rule.version, params, now, zone)
    with _pass_lock(ctx, run.lock()) as held:
        if not held:  # otra pasada de la regla, ahora
            return Counter(skipped_locked=1)
        if rule.mode != Mode.OFF:
            return _sweep(run)
        with tenant_scope(ctx) as tenant:
            found = _sql(tenant, RETIRE, run.sql(limit=MAX_PER_PASS))
        return _work(run, [("RULE_CHANGED", r, s, None) for r, s in found], Counter())


def evaluate(ctx: TenantContext, kinds: tuple[type[Pass], ...] = (Pass,)) -> Counter[str]:
    """Las reglas de `kinds` de la organización de `ctx` que se pueden ejecutar o retirar, una
    pasada cada una; un log por regla."""
    with tenant_scope(ctx) as tenant:
        rules = {rule.key: rule for rule in runnable(tenant, off=True)}
        now = clock(tenant)
        on = any(rule.mode != Mode.OFF for rule in rules.values())
        zone = local_zone(tenant) if on else None  # `OFF` solo retira: sin horario
    done: Counter[str] = Counter()
    for kind in kinds:
        found = run_pass(ctx, rules[kind.key], now, kind, zone) if kind.key in rules else Counter()
        logger.info("automations.swept", organization_id=str(ctx.organization_id),
                    rule=kind.key, **found)  # fmt: skip
        done.update(found)
    return done
