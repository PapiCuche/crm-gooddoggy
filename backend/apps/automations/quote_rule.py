"""«Cotización enviada sin respuesta» (`quote.no_response`, F11-09; ADR-049 §5, D-F11-03), con la
maquinaria de `sweep` (candado de sesión propio, transacción por sujeto, reclamo y tareas juntos,
fallos, cierre que cancela, retirada en `OFF`, topes). Nunca cambia la cotización.

- **Episodio:** la fila de la cotización (cada revisión es otra fila; revisar cancela la anterior)
  y el paso; `episode_at` = el mayor entre `sent_at` y el último `closed_at` de ese paso. Un cierre
  `RESOLVED` es final (los estados terminales no vuelven y `valid_until` no cambia tras enviarla):
  solo tras una retirada en `OFF` empieza otro, y el paso 1 vuelve a esperar `after_hours`.
- **Paso 1:** `SENT` o `VIEWED`, vigente, `episode_at <= now - after_hours` y todavía fuera de la
  ventana del paso 2: dentro de ella solo sale el recordatorio (nunca dos tareas a la vez).
- **Paso 2:** con `before_expiry_hours > 0`, vigente y `valid_until - before_expiry_hours <= now`.
- **Horario:** los dos, solo en horario; fuera, esperan a la pasada siguiente en horario mientras
  siga vigente. Si toda la ventana del paso 2 cae fuera de horario, no hay recordatorio.
- **Destinatario:** quien tiene la oportunidad (sin borrar) o, si no, quien creó la cotización;
  solo un miembro activo cuyo propio `quotes.view` la cubre. Sin nadie, `NO_RECIPIENT`, que se
  reintenta como mucho cada `NO_ONE_EVERY`; `CAPPED`, en cada pasada.
- **Cierre:** si la cotización ya no está `SENT`/`VIEWED` vigente (aceptada, rechazada, vencida,
  cancelada o revisada), sus ejecuciones abiertas pasan a `CLOSED`/`RESOLVED` y sus tareas sin
  cambios se cancelan, a cualquier hora y en cualquier modo."""

import datetime as dt
from collections import Counter
from dataclasses import dataclass
from typing import Any, ClassVar
from uuid import UUID

from apps.automations import params as schema
from apps.automations import sweep
from apps.automations.sweep import _sql
from apps.deals.models import Opportunity
from apps.quotes.models import Quote, QuoteStatus
from core.tenancy.context import TenantContext
from core.tenancy.scope import require_scope

KEY = schema.QUOTE_NO_RESPONSE
NO_ONE_EVERY = dt.timedelta(minutes=60)
OPEN = (QuoteStatus.SENT, QuoteStatus.VIEWED)
LIVE = "q.status IN ('SENT', 'VIEWED') AND q.valid_until > %(now)s"
DUE = {  # por paso; `soon` = now + before_expiry_hours (con 0, nunca hay ventana del paso 2)
    1: "q.sent_at <= %(cutoff)s AND q.valid_until > %(soon)s",
    2: "q.valid_until <= %(soon)s",
}
CANDIDATES = {  # sin ejecución abierta del paso en este modo; el paso 1, tampoco cerrada hace poco
    step: "SELECT q.id, greatest(q.sent_at, (SELECT max(r.closed_at) FROM automation_runs r"  # noqa: S608
    " WHERE r.organization_id = q.organization_id AND r.rule_id = %(rule)s"
    f" AND r.subject_id = q.id AND r.step = {step})) FROM quotes q"
    f" WHERE q.organization_id = %(org)s AND {LIVE} AND {DUE[step]}"
    " AND NOT EXISTS (SELECT 1 FROM automation_runs r WHERE r.organization_id = q.organization_id"
    f" AND r.rule_id = %(rule)s AND r.subject_id = q.id AND r.step = {step}"
    " AND (r.mode = %(mode)s AND r.status <> 'CLOSED' OR r.closed_at > "
    f"{'%(cutoff)s' if step == 1 else '%(now)s'})) ORDER BY q.valid_until, q.id LIMIT %(limit)s"
    for step in DUE
}
SUBJECT = (
    "SELECT r.id, q.id, r.step FROM automation_runs r JOIN quotes q ON q.organization_id ="
    " r.organization_id AND q.id = r.subject_id WHERE r.organization_id = %(org)s"
    " AND r.rule_id = %(rule)s"
)
BACKOFF = (  # §6: `FAILED`, pasados `2^attempts` minutos; `NO_RECIPIENT`, cada `NO_ONE_EVERY`
    " AND r.mode = %(mode)s AND (r.status = 'SKIPPED' AND (r.reason <> 'NO_RECIPIENT'"
    " OR r.updated_at <= %(quiet)s) OR r.status = 'FAILED'"
    " AND r.updated_at <= %(now)s - make_interval(mins => (2 ^ r.attempts)::int))"
)
QUERIES = {
    "ended": SUBJECT + f" AND r.status <> 'CLOSED' AND NOT ({LIVE}) ORDER BY r.updated_at, r.id"
    " LIMIT %(limit)s",
    "retries": SUBJECT + BACKOFF + f" AND r.status IN ('SKIPPED', 'FAILED') AND {LIVE}"
    f" AND (r.step = 1 AND {DUE[1]} OR r.step = 2 AND {DUE[2]})"
    " ORDER BY r.updated_at, r.id LIMIT %(limit)s",
    "second": CANDIDATES[2],
    "first": CANDIDATES[1],
}
PER_USER_ON = (  # tareas automáticas abiertas enlazadas a una cotización: solo esta regla las crea
    "SELECT assigned_user_id, count(*) FROM tasks WHERE organization_id = %(org)s"
    " AND source = 'AUTOMATION' AND quote_id IS NOT NULL AND deleted_at IS NULL"
    " AND status IN ('PENDING', 'IN_PROGRESS') GROUP BY 1"
)
LOCK_RETRY = sweep.BY_ID + BACKOFF + " FOR UPDATE SKIP LOCKED"
LAST_CLOSED = (
    "SELECT max(closed_at) FROM automation_runs WHERE organization_id = %(org)s"
    " AND rule_id = %(rule)s AND subject_id = %(subject)s AND step = %(step)s"
)


@dataclass(frozen=True)
class QuotePass(sweep.Pass):
    key: ClassVar[str] = KEY
    subject: ClassVar[str] = "quote"

    def sql(self, **more: Any) -> dict[str, Any]:
        hours = dt.timedelta(hours=1)
        return {"org": self.ctx.organization_id, "rule": self.rule, "mode": self.mode,
                "version": self.version, "key": KEY, "type": self.subject, "now": self.now,
                "cutoff": self.now - self.params["after_hours"] * hours,
                "soon": self.now + self.params["before_expiry_hours"] * hours,
                "quiet": self.now - NO_ONE_EVERY, "step": 1, **more}  # fmt: skip

    def lock(self) -> str:
        return f"automations:{self.ctx.organization_id}:{KEY}"

    def queries(self) -> dict[str, str]:
        per_user = PER_USER_ON if self.mode == "ON" else sweep.OPEN_PER_USER["SIMULATE"]
        return {**QUERIES, "per_user": per_user}

    def due(self, quote: Quote | None, step: int | None) -> dt.datetime | None:
        """`LIVE` y, con `step`, `DUE[step]`, en Python sobre la fila releída: su `sent_at`."""
        if quote is None or quote.status not in OPEN or quote.sent_at is None:
            return None
        until, args = quote.valid_until, self.sql()
        if until is None or until <= self.now:
            return None
        if step == 1 and not (quote.sent_at <= args["cutoff"] and until > args["soon"]):
            return None
        return None if step == 2 and until > args["soon"] else quote.sent_at

    def ended(self, tenant: TenantContext, subject: UUID) -> bool:
        found = Quote.objects.using(require_scope(tenant)).filter(pk=subject).first()
        return self.due(found, None) is None

    def claim(self, subject: UUID, run_id: UUID | None, counts: Counter[UUID], step: int) -> str:
        """Reclama o reintenta el paso de una cotización releída; un reintento que ya no aplica
        pasa detrás de los demás (`BEHIND`)."""
        with sweep._subject(self) as tenant:
            if run_id is not None and not _sql(tenant, LOCK_RETRY, self.sql(id=run_id)):
                return "skipped"
            quote = Quote.objects.using(require_scope(tenant)).filter(pk=subject).first()
            if quote is None or (sent := self.due(quote, step)) is None:
                if run_id is not None:
                    _sql(tenant, sweep.BEHIND, self.sql(id=run_id))
                return "skipped"
            last = _sql(tenant, LAST_CLOSED, self.sql(subject=subject, step=step))[0][0]
            episode = max(sent, last or sent)
            if run_id is None and step == 1 and episode > self.sql()["cutoff"]:
                return "skipped"
            chosen = recipients(tenant, quote)
            return sweep.record(self, tenant, subject, run_id, episode, chosen, counts, step)


def recipients(ctx: TenantContext, quote: Quote) -> list[UUID]:
    """Quien tiene la oportunidad (sin borrar) o, si no, quien creó la cotización: el primero que
    es miembro activo y la ve con su propio `quotes.view`."""
    deals = Opportunity.objects.using(require_scope(ctx)).filter(deleted_at__isnull=True)
    owner = deals.filter(pk=quote.opportunity_id).values_list("assigned_user_id", flat=True)
    for user in (owner.first() if quote.opportunity_id else None, quote.created_by_user_id):
        if user is not None and sweep._sees(ctx, user, quote, "quotes.view"):
            return [user]
    return []
