"""MEDIA-12b (#1396): las organizaciones y sucursales que guardan un nombre antiguo de zona horaria
(`US/Eastern`, `Asia/Calcutta`…, la tabla de `apps.organizations.zones`) pasan a la zona que
nombra (`America/New_York`, `Asia/Kolkata`): la misma hora con un mismo juego de datos (#1400), y
un nombre que PostgreSQL conoce, así que `media_views_today()` cuenta por su día. Las demás no se
tocan.

Cada fila cambiada deja una fila de auditoría (`SYSTEM`, sin persona): `organization.
timezone_changed` o `branch.updated`, con los ids y `{"timezone": [antes, después]}`, nada más.
Nada más cambia (ni `updated_at`). La hace `crm_migrator`, que ha de tener `BYPASSRLS` (`branches`
tiene FORCE RLS: sin él no vería ninguna y no cambiaría nada en silencio). Como mucho 5 s esperando
un bloqueo (`lock_timeout`) y 15 s por sentencia (`statement_timeout`); si se pasa, falla sin
cambiar nada y se repite. Idempotente: repetirla no encuentra ninguna fila. Hacia atrás no hace
nada (el nombre antiguo da la misma hora y PostgreSQL no lo conoce).

Filas esperadas (antes de desplegar, solo lectura): `SELECT count(*) FROM organizations WHERE
timezone = ANY(%s)` y lo mismo en `branches`, con la lista de alias.

Desplegar y volver atrás (ADR-033 §7): solo datos, ningún cambio de esquema ni CHECK nuevo. La
imagen anterior sigue aceptando un alias y puede guardarlo después de esta migración (en la ventana
del despliegue o tras volver atrás): esa fila se queda con él hasta que la imagen nueva guarde otra
vez la zona (lo mismo con una escritura por SQL directo). Para esa fila, `media_views_today()`
cuenta por el día UTC si el alias es uno de los 97 que dan `22023` (la caída queda como red de
seguridad para eso), o con el desfase fijo o la regla POSIX que PostgreSQL le da si es uno de los
16 otros (`CET`, `EST5EDT`, `UCT`…; `CET`, sin horario de verano). Las automatizaciones usan
`zoneinfo`, que conoce el alias.
"""

import json
from typing import Any

from django.db import migrations

from apps.organizations.zones import LEGACY_ZONES

FIX = """
WITH fixed AS (
  UPDATE public.{table} t SET timezone = c.zone
  FROM jsonb_each_text(%(map)s::jsonb) AS c(alias, zone)
  WHERE t.timezone = c.alias
  RETURNING t.{org} AS organization_id, t.id, old.timezone AS before, new.timezone AS after
)
INSERT INTO public.audit_logs (organization_id, actor_type, action, entity_type, entity_id, changes)
SELECT organization_id, 'SYSTEM', %(action)s, %(entity)s, id,
       jsonb_build_object('timezone', jsonb_build_array(before, after))
FROM fixed
"""
TABLES = (  # tabla, columna de la organización, acción y entidad de auditoría (las de los comandos)
    ("organizations", "id", "organization.timezone_changed", "organization"),
    ("branches", "organization_id", "branch.updated", "branch"),
)


def canonical(apps: Any, schema_editor: Any) -> None:
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")
        if not cursor.fetchone()[0]:
            raise RuntimeError("organizations 0015: run as crm_migrator with BYPASSRLS")
        cursor.execute("SET LOCAL lock_timeout = '5s'")
        cursor.execute("SET LOCAL statement_timeout = '15s'")
        cursor.execute("SELECT public.audit_ensure_partitions(0)")  # el mes en curso
        for table, org, action, entity in TABLES:
            params = {"map": json.dumps(LEGACY_ZONES), "action": action, "entity": entity}
            cursor.execute(FIX.format(table=table, org=org), params)


class Migration(migrations.Migration):
    dependencies = [
        ("organizations", "0014_organization_timezone"),
        ("audit", "0005_partition_functions_search_path"),
    ]
    operations = [migrations.RunPython(canonical, migrations.RunPython.noop)]
