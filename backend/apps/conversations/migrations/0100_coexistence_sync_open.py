"""F7-13d23 (#1429; ADR-032, ADR-002 §3.3, ADR-033 §7, revisión de #1378): buscar las
sincronizaciones de la coexistencia que la pasada visita, sin plazos elegidos por quien llama.

- `channel_accounts_sync_open(p_after, p_limit)` (nueva, `SECURITY DEFINER`): solo ids (organización
  y cuenta) de las cuentas vivas de WhatsApp en coexistencia con la libreta o el historial abiertos
  (`REQUESTED` o `IN_PROGRESS`), sin mirar fechas. Por páginas: id mayor que `p_after` (un id, no
  una hora), en orden de id, hasta 500 filas. Los plazos los aplica `syncs.close_stale` en el scope
  de cada organización.
- `channel_accounts_sync_due(p_wait, p_run, p_limit)` (de la `0089`, la que llama la imagen
  anterior): mismo OID, firma, dueño y permisos, con el cuerpo de la nueva desde el principio;
  **ignora** `p_wait` y `p_run`. Así ninguna función que `crm_app` pueda llamar deja averiguar por
  bisección la fecha de petición de una cuenta de otra organización. La imagen anterior visita
  también cuentas abiertas que aún no vencen; su `close_stale` (que no cambia) no las cierra.

Lo que sigue a la vista de `crm_app` entre organizaciones: qué cuentas (ids) tienen una
sincronización abierta. La función anterior se quita en un work item de contracción.

Desplegar y volver atrás (ADR-033 §7): sin tablas ni restricciones nuevas. Hacia atrás vuelve el
cuerpo exacto de la `0089` y se quita la nueva. `lock_timeout` de 5 s.
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import RedefineSecurityDefinerFunction, SecurityDefinerFunction

_0089 = import_module("apps.conversations.migrations.0089_coexistence_sync_deadlines")
DUE = _0089.Migration.operations[1]
BODY = (
    "SELECT a.organization_id, a.id FROM public.channel_accounts a "
    "WHERE a.platform = 'WHATSAPP' AND a.connection_mode = 'COEXISTENCE' "
    "AND a.deleted_at IS NULL "
    "AND (a.contacts_sync_state IN ('REQUESTED', 'IN_PROGRESS')"
    " OR a.history_sync_state IN ('REQUESTED', 'IN_PROGRESS')) "
    "AND a.id > coalesce({after}, '00000000-0000-0000-0000-000000000000'::uuid) "
    "ORDER BY a.id "
    "LIMIT greatest(0, least(coalesce(p_limit, 0), 500))"
)
OPEN_BODY = BODY.replace("{after}", "p_after")
OLD_BODY = BODY.replace("{after}", "NULL::uuid")


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0099_ingress_arrival_ids"),
    ]

    operations = [
        migrations.RunSQL(_0089.LOCK, migrations.RunSQL.noop),
        SecurityDefinerFunction(
            "channel_accounts_sync_open",
            arguments="p_after uuid, p_limit integer",
            argtypes="uuid, integer",
            returns="TABLE (org uuid, account uuid)",
            body=OPEN_BODY,
            search_path="pg_catalog, public, pg_temp",
        ),
        RedefineSecurityDefinerFunction(DUE, OLD_BODY),
        migrations.RunSQL(migrations.RunSQL.noop, _0089.LOCK),  # hacia atrás corre primero
    ]
