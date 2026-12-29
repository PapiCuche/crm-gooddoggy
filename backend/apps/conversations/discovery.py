"""Quién tiene trabajo pendiente en las demás organizaciones (F7-13d25, #1440; ADR-002 §3.3, ADR-029
§6 y §12). Las funciones `SECURITY DEFINER` (`*_open`, `0103`) solo dicen **quién** tiene algo
abierto (ids, por páginas de id, sin mirar fechas ni ordenar por ellas): ninguna deja averiguar por
bisección una fecha de otra organización. **Cuándo** le toca y **en qué orden** se decide aquí, en
el scope de cada organización (RLS, como `crm_app`), con el mismo predicado, el mismo plazo de los
ajustes y el mismo orden que hacían antes las funciones: la cadencia no cambia.

Una pasada pide como mucho `PAGES` páginas de `PAGE`; si para antes del final, la siguiente de
este proceso sigue donde quedó. Una pasada que empieza a mitad y llega al final da la vuelta y sigue
desde el principio hasta donde empezó (incluido), así que ve cada fila como mucho una vez y nadie se
queda sin turno (F7-13d28). El orden («la más atrasada primero») vale sobre todo lo que la pasada
ve. Cada organización se lee en su propia transacción: un fallo de la base en una (también un
tiempo agotado) se registra y la pasada sigue con las demás; uno de la conexión para la pasada y
la siguiente empieza por las que no se probaron.
Nunca dentro de un `tenant_scope`: el de cada organización no se anida con otro
(`TenantContextError`)."""

import datetime as dt
from collections import Counter
from collections.abc import Callable
from typing import Any
from uuid import UUID

from django.db import Error, InterfaceError, OperationalError, connection

from core.observability import reporting
from core.observability.logging import get_logger
from core.tenancy.context import TenantContext, require_no_tenant
from core.tenancy.scope import tenant_scope

logger = get_logger(__name__)
Row = tuple[UUID, ...]
INCOMPLETE = "discovery.pass_incomplete"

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
# El de `messages_queued_organizations` (`0004`) y el de `messages_sending_organizations` (`0014`),
# también con la organización del scope: no confían solo en RLS (F7-13d28).
QUEUED_DUE = (
    "SELECT min(created_at) FROM public.messages WHERE organization_id = %s "
    "AND delivery_status = 'QUEUED' AND created_at < %s"
)
SENDING_DUE = (
    "SELECT min(sending_at) FROM public.messages WHERE organization_id = %s "
    "AND delivery_status = 'SENDING' AND sending_at <= %s"
)


def _page(function: str, after: UUID | None) -> list[Row]:
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT * FROM public.{function}(%s, %s)", [after, PAGE])  # noqa: S608
        return [tuple(UUID(str(v)) for v in row) for row in cursor.fetchall()]


def _rotate(
    fetch: Callable[[UUID | None], list[Row]], start: UUID | None
) -> tuple[list[Row], UUID | None]:
    """Como mucho `PAGES` llamadas a `fetch` desde `start`; al final, si empezó a mitad, desde el
    principio hasta `start` incluido (las filas van en orden de id, el último valor de cada una;
    `UUID` se ordena como `uuid` en PostgreSQL). Devuelve las filas y dónde sigue la siguiente."""
    rows: list[Row] = []
    after, wrapped = start, False
    for _ in range(PAGES):
        page = fetch(after)
        if wrapped and start is not None:
            kept = [row for row in page if row[-1] <= start]
            rows += kept
            if len(kept) < len(page) or (kept and kept[-1][-1] == start):
                return rows, start  # dio la vuelta entera: la siguiente sigue tras `start`
        else:
            rows += page
        if len(page) < PAGE:  # el final
            if wrapped or start is None:
                return rows, None
            after, wrapped = None, True  # empezó a mitad: sigue desde el principio
            continue
        after = page[-1][-1]
    return rows, after


def candidates(function: str) -> list[Row]:
    """Las filas de `function(p_after, p_limit)` en orden de id, desde donde quedó la pasada
    anterior de este proceso, dando la vuelta una vez como mucho, hasta `PAGES` páginas."""
    rows, _NEXT[function] = _rotate(lambda after: _page(function, after), _NEXT.get(function))
    return rows


def broken(error: Error) -> bool:
    """¿Falló la conexión y no la organización? `InterfaceError`, un `OperationalError` sin
    `SQLSTATE` (p. ej., no se pudo conectar), la clase `08` o `57P0x` (el servidor cortó). Un
    `57014` (`statement_timeout`) es de esa organización."""
    code = getattr(error.__cause__, "sqlstate", None)
    if isinstance(error, InterfaceError) or (code is None and isinstance(error, OperationalError)):
        return True
    return code is not None and (code.startswith("08") or code.startswith("57P0"))


def _resume(function: str, rows: list[Row], untried: list[UUID]) -> None:
    """Tras un corte: la pasada siguiente empieza por la primera fila de las organizaciones sin
    probar (el cursor, en la fila anterior). La que cortó vuelve cuando el círculo llega a ella,
    así que una que corta siempre no deja sin turno a las que van detrás."""
    left = set(untried)
    first = next((n for n, row in enumerate(rows) if row[0] in left), None)
    if first:  # nunca la 0: antes va al menos una fila de la que cortó
        _NEXT[function] = rows[first - 1][-1]


def _each(
    function: str, rows: list[Row], read: Callable[[UUID, Any], list[Any]]
) -> list[tuple[UUID, list[Any]]]:
    """`read` en el scope de cada organización de `rows` (en el orden en que aparecen), cada una
    en su transacción. Un fallo de la base de una organización (también un tiempo agotado) la
    deja fuera solo a ella; uno de la conexión (`broken`) para la pasada enseguida, sin probar las
    demás contra una base que no contesta, y la siguiente empieza por las que no se probaron. Se
    registra el id, el tipo del error y su código, nunca su texto, y una sola alerta por pasada
    (registro y Sentry, sin ids ni texto). Un fallo que no es de la base (del código) no se
    esconde: para la pasada."""
    organization_ids = list(dict.fromkeys(row[0] for row in rows))
    done: list[tuple[UUID, list[Any]]] = []
    failed: Counter[str] = Counter()
    aborted = False
    for n, organization_id in enumerate(organization_ids):
        try:
            with (
                tenant_scope(TenantContext(organization_id, "celery")),
                connection.cursor() as cursor,
            ):
                done.append((organization_id, read(organization_id, cursor)))
        except Error as error:
            failed[type(error).__name__] += 1
            logger.warning("discovery.organization_failed", function=function,
                           organization_id=str(organization_id), error=type(error).__name__,
                           sqlstate=getattr(error.__cause__, "sqlstate", None))  # fmt: skip
            if aborted := broken(error):
                _resume(function, rows, organization_ids[n + 1 :])
                break
    if failed:
        context = {"function": function, "failed": failed.total(), "errors": sorted(failed),
                   "aborted": aborted}  # fmt: skip
        logger.error(INCOMPLETE, **context)
        try:  # `ERROR` en el registro no llega a Sentry (`event_level=None`)
            reporting.reporter().capture_message(
                INCOMPLETE, context, fingerprint=[INCOMPLETE, function]
            )
        except Exception:  # noqa: BLE001 — un reporte roto no frena la pasada
            logger.warning("discovery.report_failed", function=function)
    return done


def _cap(limit: int | None, top: int) -> int:
    return max(0, min(limit or 0, top))


def health_due(before: dt.datetime, limit: int) -> list[tuple[UUID, UUID]]:
    """(organización, cuenta) a las que les toca la comprobación de salud: sin comprobación ni
    intento desde `before`, la más atrasada primero (la nunca comprobada antes), hasta 500."""
    require_no_tenant("health_due")
    if not (cap := _cap(limit, 500)):
        return []
    accounts: dict[UUID, list[UUID]] = {}
    found = candidates("channel_accounts_health_open")
    for organization_id, account_id in found:
        accounts.setdefault(organization_id, []).append(account_id)

    def read(organization_id: UUID, cursor: Any) -> list[Any]:
        cursor.execute(HEALTH_DUE, [accounts[organization_id], before, before])
        return list(cursor.fetchall())

    due: list[tuple[dt.datetime | None, UUID, UUID]] = []
    for organization_id, rows in _each("channel_accounts_health_open", found, read):
        due += [(at, pk, organization_id) for pk, at in rows]
    due.sort(key=lambda row: (row[0] is not None, row[0] or before, row[1]))
    return [(organization_id, pk) for _, pk, organization_id in due[:cap]]


def organizations(function: str, sql: str, before: dt.datetime, limit: int) -> list[UUID]:
    """Las organizaciones con un mensaje vencido según `sql`, la de mensaje más antiguo primero."""
    require_no_tenant(function)
    if not (cap := _cap(limit, 1000)):
        return []

    def read(organization_id: UUID, cursor: Any) -> list[Any]:
        cursor.execute(sql, [organization_id, before])
        return list(cursor.fetchall())

    oldest: list[tuple[dt.datetime, UUID]] = []
    for organization_id, [(at,)] in _each(function, candidates(function), read):
        if at is not None:
            oldest.append((at, organization_id))
    return [organization_id for _, organization_id in sorted(oldest)[:cap]]
