"""Quién tiene trabajo pendiente en las demás organizaciones (F7-13d25, #1440; ADR-002 §3.3, ADR-029
§6 y §12). Las funciones `SECURITY DEFINER` (`*_open`, `0103`) solo dicen **quién** tiene algo
abierto (ids, por páginas de id, sin mirar fechas ni ordenar por ellas): ninguna deja averiguar por
bisección una fecha de otra organización. **Cuándo** le toca y **en qué orden** se decide aquí, en
el scope de cada organización (RLS, como `crm_app`), con el mismo predicado, el mismo plazo de los
ajustes y el mismo orden que hacían antes las funciones: la cadencia no cambia.

Una pasada recorre como mucho `PAGES` páginas de `PAGE`; si para antes del final, la siguiente de
este proceso sigue donde quedó y al final vuelve al principio, así que nadie se queda sin turno. El
orden («la más atrasada primero») vale sobre todo lo que la pasada ve. Nunca dentro de un
`tenant_scope`: el de cada organización no se anida con otro (`TenantContextError`)."""

import datetime as dt
from collections.abc import Callable
from typing import Any
from uuid import UUID

from django.db import connection

from core.tenancy.context import TenantContext, require_no_tenant
from core.tenancy.scope import tenant_scope

PAGE = 500  # filas por página (el tope de las funciones `*_open`)
PAGES = 20  # páginas por pasada, como mucho
_NEXT: dict[str, UUID | None] = {}  # dónde sigue la pasada siguiente de cada función (este proceso)

# El predicado de `channel_accounts_health_due` de la `0052`, en el scope de una organización: una
# comprobación más de 5 minutos en el futuro, o un intento futuro, cuentan como ninguno (F7b-06i/j).
HEALTH_DUE = (
    "SELECT a.id, greatest(t.checked, t.tried) FROM public.channel_accounts a "
    "CROSS JOIN LATERAL (SELECT CASE WHEN a.health_attempt_at <= now() "
    "THEN a.health_attempt_at END AS tried, CASE WHEN a.last_healthcheck_at <= now() + "
    "interval '5 minutes' THEN a.last_healthcheck_at END AS checked) t "
    "WHERE a.id = ANY(%s) AND a.platform IN ('WHATSAPP', 'MESSENGER', 'INSTAGRAM') "
    "AND a.deleted_at IS NULL AND a.status IN ('PENDING', 'CONNECTED', 'DEGRADED') "
    "AND (t.checked IS NULL OR t.checked <= %s) AND (t.tried IS NULL OR t.tried <= %s)"
)
QUEUED_DUE = (  # el de `messages_queued_organizations` (`0004`)
    "SELECT min(created_at) FROM public.messages "
    "WHERE delivery_status = 'QUEUED' AND created_at < %s"
)
SENDING_DUE = (  # el de `messages_sending_organizations` (`0014`)
    "SELECT min(sending_at) FROM public.messages "
    "WHERE delivery_status = 'SENDING' AND sending_at <= %s"
)


def candidates(function: str) -> list[tuple[UUID, ...]]:
    """Las filas de `function(p_after, p_limit)` en orden de id, desde donde quedó la pasada
    anterior de este proceso, hasta el final o `PAGES` páginas."""
    rows: list[tuple[UUID, ...]] = []
    after = _NEXT.get(function)
    for _ in range(PAGES):
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT * FROM public.{function}(%s, %s)", [after, PAGE])  # noqa: S608
            page = [tuple(UUID(str(v)) for v in row) for row in cursor.fetchall()]
        rows += page
        if len(page) < PAGE:
            _NEXT[function] = None  # el final: la siguiente vuelve al principio
            return rows
        after = page[-1][-1]
    _NEXT[function] = after
    return rows


def _in_scope(organization_id: UUID, read: Callable[[Any], list[Any]]) -> list[Any]:
    with tenant_scope(TenantContext(organization_id, "celery")), connection.cursor() as cursor:
        return read(cursor)


def _cap(limit: int | None, top: int) -> int:
    return max(0, min(limit or 0, top))


def health_due(before: dt.datetime, limit: int) -> list[tuple[UUID, UUID]]:
    """(organización, cuenta) a las que les toca la comprobación de salud: sin comprobación ni
    intento desde `before`, la más atrasada primero (la nunca comprobada antes), hasta 500."""
    require_no_tenant("health_due")
    if not (cap := _cap(limit, 500)):
        return []
    accounts: dict[UUID, list[UUID]] = {}
    for organization_id, account_id in candidates("channel_accounts_health_open"):
        accounts.setdefault(organization_id, []).append(account_id)
    due: list[tuple[dt.datetime | None, UUID, UUID]] = []
    for organization_id, ids in accounts.items():

        def read(cursor: Any, ids: list[UUID] = ids) -> list[Any]:
            cursor.execute(HEALTH_DUE, [ids, before, before])
            return list(cursor.fetchall())

        due += [(at, pk, organization_id) for pk, at in _in_scope(organization_id, read)]
    due.sort(key=lambda row: (row[0] is not None, row[0] or before, row[1]))
    return [(organization_id, pk) for _, pk, organization_id in due[:cap]]


def organizations(function: str, sql: str, before: dt.datetime, limit: int) -> list[UUID]:
    """Las organizaciones con un mensaje vencido según `sql`, la de mensaje más antiguo primero."""
    require_no_tenant(function)
    if not (cap := _cap(limit, 1000)):
        return []
    oldest: list[tuple[dt.datetime, UUID]] = []
    for (organization_id,) in candidates(function):

        def read(cursor: Any) -> list[Any]:
            cursor.execute(sql, [before])
            return list(cursor.fetchall())

        (at,) = _in_scope(organization_id, read)[0]
        if at is not None:
            oldest.append((at, organization_id))
    return [organization_id for _, organization_id in sorted(oldest)[:cap]]
