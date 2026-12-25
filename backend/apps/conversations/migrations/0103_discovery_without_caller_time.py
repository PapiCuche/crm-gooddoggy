"""F7-13d25 (#1440; ADR-002 §3.3, ADR-029 §6 y §12, ADR-033 §7, revisión de #1438): ninguna
función `SECURITY DEFINER` que `crm_app` pueda llamar filtra ni ordena las filas de otras
organizaciones por una hora que elige quien llama.

Funciones nuevas (`SECURITY DEFINER`, dueño `crm_migrator`, `search_path` con `pg_temp` al final,
sin `EXECUTE` para `PUBLIC`): solo ids, sin mirar fechas ni ordenar por ellas, por páginas de id
(`id > p_after`, hasta 500 filas):

- `channel_accounts_health_open(p_after, p_limit)`: (organización, cuenta) de las cuentas vivas de
  WhatsApp, Messenger e Instagram en `PENDING`, `CONNECTED` o `DEGRADED`.
- `messages_queued_open(p_after, p_limit)`: las organizaciones con algún mensaje `QUEUED`.
- `messages_sending_open(p_after, p_limit)`: las organizaciones con algún mensaje `SENDING`.

A quién le toca y en qué orden lo decide la aplicación en el scope de cada organización
(`discovery`), con el mismo predicado, el mismo plazo de los ajustes y el mismo orden de antes.

Las funciones anteriores (las que llama la imagen anterior) conservan su OID, firma, dueño,
`search_path` y permisos, pero **ignoran** `p_before`: toman `now()` menos el plazo por omisión de
producción (salud 15 minutos, cola 5, `SENDING` 15) y ordenan por id, no por fecha. Con esos
plazos, la imagen anterior comprueba y barre lo mismo que antes; sus barredores vuelven a filtrar en
el scope de cada organización con sus ajustes, así que nunca cierran ni reencolan antes de tiempo.

Lo que sigue a la vista de `crm_app` entre organizaciones: qué organizaciones tienen mensajes en
cola o enviándose y qué cuentas están vivas en un estado que se comprueba (ids). Las firmas
anteriores se quitan en un work item de contracción.

Desplegar y volver atrás (ADR-033 §7): sin tablas, columnas ni restricciones nuevas. Hacia atrás
vuelven los cuerpos exactos (y el `search_path` con `pg_temp` que la `0004` fijó con `ALTER`) y
se quitan las funciones nuevas.
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import RedefineSecurityDefinerFunction, SecurityDefinerFunction

PG = "pg_catalog, public, pg_temp"
ZERO = "'00000000-0000-0000-0000-000000000000'::uuid"
CAP = "LIMIT greatest(0, least(coalesce(p_limit, 0), 500))"
_0004 = import_module("apps.conversations.migrations.0004_messages_queued_sweeper")
_0014 = import_module("apps.conversations.migrations.0014_sending_sweeper")
_0052 = import_module("apps.conversations.migrations.0052_channel_health_future_check")
HEALTH = _0052.Migration.operations[0]
SENDING = _0014.Migration.operations[-1]
_Q = _0004.Migration.operations[1]
# La `0004` fijó el `search_path` con un `ALTER` aparte: el cuerpo anterior vuelve con ese.
QUEUED = SecurityDefinerFunction(
    _Q.name, _Q.arguments, _Q.argtypes, _Q.returns, _Q.body, language=_Q.language, search_path=PG
)

HEALTH_OPEN = (  # texto fijo, sin datos
    "SELECT a.organization_id, a.id FROM public.channel_accounts a "  # noqa: S608
    "WHERE a.platform IN ('WHATSAPP', 'MESSENGER', 'INSTAGRAM') AND a.deleted_at IS NULL "
    "AND a.status IN ('PENDING', 'CONNECTED', 'DEGRADED') "
    f"AND a.id > coalesce(p_after, {ZERO}) ORDER BY a.id {CAP}"
)


def _orgs(status: str) -> str:
    return (  # texto fijo, sin datos
        f"SELECT m.organization_id FROM public.messages m WHERE m.delivery_status = '{status}' "  # noqa: S608
        f"AND m.organization_id > coalesce(p_after, {ZERO}) "
        f"GROUP BY m.organization_id ORDER BY m.organization_id {CAP}"
    )


def _fixed(body: str, before: str, minutes: int, order: str, by: str) -> str:
    """El cuerpo anterior con `now()` menos el plazo por omisión en vez de `p_before` y por id."""
    return body.replace(before, f"(now() - interval '{minutes} minutes')").replace(order, by)


HEALTH_OLD = _fixed(
    HEALTH.body, "p_before", 15, "ORDER BY greatest(t.checked, t.tried) NULLS FIRST, a.id",
    "ORDER BY a.id",
)  # fmt: skip
QUEUED_OLD = _fixed(
    QUEUED.body, "p_before", 5, "ORDER BY min(created_at)", "ORDER BY organization_id"
)
SENDING_OLD = _fixed(
    SENDING.body, "p_before", 15, "ORDER BY min(sending_at)", "ORDER BY organization_id"
)


def _open(name: str, returns: str, body: str) -> SecurityDefinerFunction:
    return SecurityDefinerFunction(
        name, "p_after uuid, p_limit integer", "uuid, integer", returns, body, search_path=PG
    )


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0102_validate_social_media_source"),
    ]

    operations = [
        migrations.RunSQL("SET LOCAL lock_timeout = '5s'", migrations.RunSQL.noop),
        _open("channel_accounts_health_open", "TABLE (org uuid, account uuid)", HEALTH_OPEN),
        _open("messages_queued_open", "SETOF uuid", _orgs("QUEUED")),
        _open("messages_sending_open", "SETOF uuid", _orgs("SENDING")),
        RedefineSecurityDefinerFunction(HEALTH, HEALTH_OLD),
        RedefineSecurityDefinerFunction(QUEUED, QUEUED_OLD),
        RedefineSecurityDefinerFunction(SENDING, SENDING_OLD),
        migrations.RunSQL(migrations.RunSQL.noop, "SET LOCAL lock_timeout = '5s'"),
    ]
