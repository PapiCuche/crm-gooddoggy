"""F11-05b (#1216; revisión de #1219): índice parcial de los reintentos del barrido,
`(organization_id, rule_id, updated_at) WHERE status IN ('SKIPPED', 'FAILED')`. Sin él, la consulta
de reintentos recorre todas las ejecuciones abiertas de la regla.

Mismo patrón que 0002: **no atómica**, `CREATE INDEX CONCURRENTLY` con `lock_timeout` de 5 s; un
índice `INVALID` de un intento anterior se borra antes de crearlo, uno válido se reutiliza y uno con
ese nombre y otra definición hace fallar la migración. Solo un índice: la imagen anterior sigue
escribiendo igual. Hacia atrás, `DROP INDEX CONCURRENTLY`."""

from typing import Any

from django.db import migrations, models

INDEX = "automation_runs_retry_idx"
STATE = (
    "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i JOIN pg_class c"
    " ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = 'public' AND c.relname = %s"
)
CREATE = (
    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON public.automation_runs"
    " (organization_id, rule_id, updated_at) WHERE status IN ('SKIPPED', 'FAILED')"
)
DEFINITION = (
    f"CREATE INDEX {INDEX} ON public.automation_runs USING btree"
    " (organization_id, rule_id, updated_at) WHERE ((status)::text = ANY"
    " ((ARRAY['SKIPPED'::character varying, 'FAILED'::character varying])::text[]))"
)
DROP = f"DROP INDEX CONCURRENTLY IF EXISTS public.{INDEX}"


def _run(schema_editor: Any, *steps: str) -> None:
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET lock_timeout = '5s'")
        try:
            for step in steps:
                cursor.execute(step)
        finally:
            cursor.execute("RESET lock_timeout")


def _state(schema_editor: Any) -> tuple[bool, str] | None:
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(STATE, [INDEX])
        row = cursor.fetchone()
    return None if row is None else (row[0], row[1])


def create(apps: Any, schema_editor: Any) -> None:
    found = _state(schema_editor)
    _run(schema_editor, *((DROP,) if found and not found[0] else ()), CREATE)
    if _state(schema_editor) != (True, DEFINITION):  # `IF NOT EXISTS` solo mira el nombre
        raise RuntimeError(f"0003: {INDEX} ya existe con otra definición; bórralo y repítela")


def drop(apps: Any, schema_editor: Any) -> None:
    _run(schema_editor, DROP)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("automations", "0002_automation_runs_open_uq"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddIndex(
                    model_name="automationrun",
                    index=models.Index(
                        condition=models.Q(("status__in", ["SKIPPED", "FAILED"])),
                        fields=["organization_id", "rule", "updated_at"],
                        name=INDEX,
                    ),
                ),
            ],
            database_operations=[migrations.RunPython(create, drop)],
        ),
    ]
