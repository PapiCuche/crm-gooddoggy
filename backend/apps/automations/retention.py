"""F11-10 (#1185; D-F11-07): la purga diaria del historial de ejecuciones, a 180 días.

Como `crm_app` bajo RLS, una organización a la vez y cada tanda en su transacción (`SYSTEM`).
Borra solo ejecuciones `CLOSED` o `DEAD` con sus tres fechas a más de 180 días; la base lo vuelve a
comprobar (`automation_runs_retention`) y audita cada sentencia con los conteos
(`automation_runs_purged`, migración 0004). Una `DEAD` sigue abierta para el barrido (bloquea su
sujeto, `automation_runs_open_uq`): solo se elige cuando su episodio terminó (la conversación ya no
espera, espera desde después de `episode_at` o ya no existe), así que la purga no suele volver a
armar un aviso del mismo episodio. Excepción: en el caso b) de F11-04, `awaiting_reply_since` puede
pasar a una hora posterior dentro de un mismo episodio; la purga puede entonces volver a armar el
aviso, lo mismo que haría el barrido si hubiera visto la ventana sin espera. Una `DEAD` de una
cotización (F11-09), cuando la cotización ya no está `SENT`/`VIEWED` vigente (o ya no existe): su
episodio no vuelve. Las tareas enlazadas (`task_ids`, sin FK) no se tocan. Con
`AUTOMATIONS_ENABLED` apagado no consulta nada."""

import time
from collections import Counter

from django.db import connections

from apps.automations.commands import globally_on
from apps.organizations.models import Organization
from core.observability.logging import get_logger
from core.tenancy.context import TenantContext
from core.tenancy.scope import require_scope, tenant_scope

logger = get_logger(__name__)
BATCH, MAX_BATCHES, RUN_SECONDS = 500, 20, 600.0  # por tanda, por organización, por purga
TIMEOUTS = (
    "SELECT set_config('lock_timeout', '5s', true), set_config('statement_timeout', '30s', true)"
)
PURGE = (  # el orden de `automation_runs_age_idx`; una fila bloqueada se salta, no se espera
    "WITH old AS MATERIALIZED (SELECT r.id FROM automation_runs r"
    " WHERE r.organization_id = %(org)s AND r.status IN ('CLOSED', 'DEAD')"
    " AND greatest(r.created_at, r.updated_at, r.closed_at) < now() - interval '4320 hours'"
    " AND r.created_at < now() - interval '4320 hours'"  # 180 días, sin la zona de la sesión
    " AND (r.status = 'CLOSED' OR r.subject_type = 'conversation' AND NOT EXISTS (SELECT 1"
    " FROM conversations c WHERE c.organization_id = r.organization_id AND c.id = r.subject_id"
    " AND c.awaiting_reply_since <= r.episode_at) OR r.subject_type = 'quote' AND NOT EXISTS"
    " (SELECT 1 FROM quotes q WHERE q.organization_id = r.organization_id AND q.id = r.subject_id"
    " AND q.status IN ('SENT', 'VIEWED') AND q.valid_until > now()))"  # F11-09: sigue vigente
    " ORDER BY r.created_at, r.id LIMIT %(limit)s FOR UPDATE OF r SKIP LOCKED)"
    " DELETE FROM automation_runs r USING old WHERE r.id = old.id"
)


def purge_batch(ctx: TenantContext, limit: int) -> int:
    """Una tanda de la organización de `ctx`, en su `tenant_scope`. Devuelve cuántas borró."""
    with tenant_scope(ctx) as tenant, connections[require_scope(tenant)].cursor() as cursor:
        cursor.execute(TIMEOUTS)
        cursor.execute(PURGE, {"org": ctx.organization_id, "limit": limit})
        return int(cursor.rowcount)


def purge() -> dict[str, int]:
    """Todas las organizaciones (cualquier estado: el historial envejece igual), hasta
    `MAX_BATCHES` tandas cada una y `RUN_SECONDS` en total (se mira entre tandas); un fallo no
    detiene a las demás. Solo cuentas en el log."""
    done = Counter(organizations=0, deleted=0, capped=0, failed=0, timeout=0)
    if not globally_on():
        return dict(done)
    deadline = time.monotonic() + RUN_SECONDS
    for organization_id in list(Organization.objects.order_by("pk").values_list("pk", flat=True)):
        done["organizations"] += 1
        ctx = TenantContext(organization_id, "celery")
        try:
            for _ in range(MAX_BATCHES):
                deleted = purge_batch(ctx, BATCH)
                done["deleted"] += deleted
                if deleted < BATCH or time.monotonic() > deadline:
                    break
            else:
                done["capped"] += 1
        except Exception as error:  # noqa: BLE001 — una organización no detiene a las demás
            logger.error("automations.purge_failed", organization_id=str(organization_id),
                         error=type(error).__name__)  # fmt: skip
            done["failed"] += 1
        if time.monotonic() > deadline:
            done["timeout"] += 1  # lo que falte, mañana
            break
    logger.info("automations.runs_purged", **done)
    return dict(done)
