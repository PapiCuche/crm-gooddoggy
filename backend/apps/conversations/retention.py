"""MEDIA-10 (#1272; ADR-054 §8, D-MEDIA-06, C2): la purga de los medios por antigüedad.

Los archivos `message-media` y `message-media-out` creados hace más de `MEDIA_RETENTION_DAYS` (365,
D-MEDIA-06), sin un mensaje más reciente que los use ni un envío en curso (`QUEUED`, `SENDING`)
sobre ellos. Una organización a la vez, cada tanda en su `tenant_scope` (`app_current_tenant()` y
RLS), como `crm_app`. Tres pasos, para que una caída nunca deje una fila sin marca sobre un blob
borrado ni un blob sin fila:
1. Reclamo (`FOR UPDATE SKIP LOCKED`; `purge_started_at`), en su transacción: desde ahí el archivo
   ya no se sirve (`selectors.SERVABLE` y `SENDABLE`) y el chat lo da por eliminado.
2. `storage.delete` de cada uno, fuera de toda transacción (idempotente). Uno que falla queda
   reclamado y se reintenta pasado `RETRY_SECONDS`.
3. Marca (`purged_at`), solo de los borrados y aún sin marca, y **una** fila de auditoría por tanda
   (`media.purged`: cuántos por propósito y sus ids; nunca clave ni nombre).
La fila y el mensaje nunca se borran. La base lo vuelve a exigir (`files_purge_guard`,
`files.0006`).

`MEDIA_PURGE_MODE`: `off` (por omisión) no consulta nada; `dry_run` cuenta lo vencido en una
transacción de solo lectura y lo registra (ids de organización y conteos), sin auditoría; `on`
purga. C2: no se enciende sobre datos reales hasta verificar su cobertura legal."""

import time
from collections import Counter
from uuid import UUID

from django.conf import settings
from django.db import connections

from apps.audit.services import Entity, record
from apps.organizations.models import Organization
from core import storage
from core.observability.logging import get_logger
from core.tenancy.context import ActorType, TenantContext
from core.tenancy.scope import require_scope, tenant_scope

logger = get_logger(__name__)
BATCH, MAX_BATCHES, RUN_SECONDS = 200, 10, 600.0  # por tanda, por organización, por pasada
RETRY_SECONDS = 900  # un reclamo sin marca (borrado fallido o caída) se reintenta pasado esto
TIMEOUTS = (
    "SELECT set_config('lock_timeout', '5s', true), set_config('statement_timeout', '30s', true)"
)
DUE = (
    " FROM files f WHERE f.organization_id = app_current_tenant()"
    " AND f.purpose IN ('message-media', 'message-media-out') AND f.purged_at IS NULL"
    " AND f.created_at < now() - make_interval(days => %(days)s)"
    " AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.organization_id = f.organization_id"
    " AND m.file_id = f.id AND (m.created_at >= now() - make_interval(days => %(days)s)"
    " OR m.delivery_status IN ('QUEUED', 'SENDING')))"
    " AND NOT EXISTS (SELECT 1 FROM message_attachments a JOIN messages m"
    " ON m.organization_id = a.organization_id AND m.id = a.message_id"
    " WHERE a.organization_id = f.organization_id AND a.file_id = f.id"
    " AND m.created_at >= now() - make_interval(days => %(days)s))"
)
CLAIM = (
    "WITH due AS MATERIALIZED (SELECT f.id" + DUE + " AND (f.purge_started_at IS NULL"  # noqa: S608
    " OR f.purge_started_at < now() - make_interval(secs => %(retry)s))"
    " ORDER BY f.created_at, f.id LIMIT %(limit)s FOR UPDATE OF f SKIP LOCKED)"
    " UPDATE files f SET purge_started_at = now() FROM due WHERE f.id = due.id"
    " RETURNING f.id, f.storage_key"
)
MARK = (
    "UPDATE files SET purged_at = now() WHERE organization_id = app_current_tenant()"
    " AND id = ANY(%s) AND purge_started_at IS NOT NULL AND purged_at IS NULL"
    " RETURNING id, purpose"
)
SIMULATE = "SELECT f.purpose, count(*)" + DUE + " GROUP BY f.purpose ORDER BY f.purpose"


def _floor(days: int) -> int:
    if days < settings.MEDIA_RETENTION_FLOOR:
        raise ValueError(f"plazo menor que {settings.MEDIA_RETENTION_FLOOR} días")
    return days


def purge_batch(ctx: TenantContext, days: int, limit: int = BATCH) -> tuple[int, int, int]:
    """Una tanda de la organización de `ctx`: (reclamados, purgados, borrados fallidos)."""
    args = {"days": _floor(days), "retry": RETRY_SECONDS, "limit": limit}
    with tenant_scope(ctx) as tenant, connections[require_scope(tenant)].cursor() as cursor:
        cursor.execute(TIMEOUTS)
        cursor.execute(CLAIM, args)
        claimed: list[tuple[UUID, str]] = cursor.fetchall()
    deleted, failed, blobs = [], 0, storage.storage()
    for pk, key in claimed:
        try:
            blobs.delete(key)
        except Exception as error:  # noqa: BLE001 — queda reclamado: la próxima pasada lo repite
            logger.warning("media.purge_delete_failed", file_id=str(pk), error=type(error).__name__)
            failed += 1
        else:
            deleted.append(pk)
    if not deleted:
        return len(claimed), 0, failed
    with tenant_scope(ctx) as tenant, connections[require_scope(tenant)].cursor() as cursor:
        cursor.execute(TIMEOUTS)
        cursor.execute(MARK, [deleted])
        marked: list[tuple[UUID, str]] = cursor.fetchall()
        if marked:  # solo lo que esta tanda marcó: otra pasada que llegó antes ya lo contó
            ids = sorted(str(pk) for pk, _ in marked)
            purposes = dict(Counter(purpose for _, purpose in marked))
            record(tenant, "media.purged", Entity("file"), {},
                   {"count": len(ids), "purposes": purposes, "file_ids": ids},
                   actor=(ActorType.SYSTEM, None))  # fmt: skip
    return len(claimed), len(marked), failed


def simulate(ctx: TenantContext, days: int) -> dict[str, int]:
    """`dry_run`: cuántos archivos vencidos hay por propósito, en una transacción de solo
    lectura."""
    with tenant_scope(ctx) as tenant, connections[require_scope(tenant)].cursor() as cursor:
        cursor.execute("SET LOCAL transaction_read_only = on")
        cursor.execute(TIMEOUTS)
        cursor.execute(SIMULATE, {"days": _floor(days)})
        return {purpose: int(count) for purpose, count in cursor.fetchall()}


def purge() -> dict[str, int]:
    """Todas las organizaciones (los medios envejecen en cualquier estado), hasta `MAX_BATCHES`
    tandas cada una y `RUN_SECONDS` en total; un fallo no detiene a las demás. El registro final
    (`media.purge_done`) es la métrica: solo conteos."""
    mode, days = settings.MEDIA_PURGE_MODE, settings.MEDIA_RETENTION_DAYS
    done = Counter(organizations=0, due=0, claimed=0, purged=0, failed=0, errors=0, timeout=0)
    if mode not in ("dry_run", "on"):
        return dict(done)  # apagada: ni una consulta
    if days < settings.MEDIA_RETENTION_FLOOR:
        logger.error("media.purge_refused", mode=mode, days=days)
        return dict(done)
    deadline = time.monotonic() + RUN_SECONDS
    for organization_id in list(Organization.objects.order_by("pk").values_list("pk", flat=True)):
        done["organizations"] += 1
        ctx = TenantContext(organization_id, "celery")
        try:
            if mode == "dry_run":
                found = simulate(ctx, days)
                done["due"] += sum(found.values())
                logger.info("media.purge_simulated", organization_id=str(organization_id), **found)
            for _ in range(MAX_BATCHES if mode == "on" else 0):
                claimed, purged, failed = purge_batch(ctx, days)
                done.update(claimed=claimed, purged=purged, failed=failed)
                if claimed < BATCH or time.monotonic() > deadline:
                    break
        except Exception as error:  # noqa: BLE001 — una organización no detiene a las demás
            logger.error("media.purge_failed", organization_id=str(organization_id),
                         error=type(error).__name__)  # fmt: skip
            done["errors"] += 1
        if time.monotonic() > deadline:
            done["timeout"] += 1  # lo que falte, mañana
            break
    logger.info("media.purge_done", mode=mode, **done)
    return dict(done)
