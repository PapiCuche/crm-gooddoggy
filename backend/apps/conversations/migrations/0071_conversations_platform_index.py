"""F6-PERF-01 (#1157): índice de la lista de una red, `(organization_id, platform,
last_message_at DESC, id DESC)`: la página de una red poco usada lee solo sus filas, no todas las
de la organización. Mismo patrón que la `0067`: **no atómica**,
`CREATE INDEX CONCURRENTLY` con `lock_timeout` de 5 s (no bloquea las escrituras); un índice
`INVALID` de un intento anterior se borra antes de crearlo, uno válido se reutiliza y uno con ese
nombre y otra definición hace fallar la migración. Hacia atrás, `DROP INDEX CONCURRENTLY`."""

from typing import Any

from django.db import migrations, models

INDEX = "conversations_platform_idx"
STATE = (
    "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i JOIN pg_class c"
    " ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = 'public' AND c.relname = %s"
)
CREATE = (
    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON public.conversations"
    " (organization_id, platform, last_message_at DESC, id DESC)"
)
DEFINITION = (
    f"CREATE INDEX {INDEX} ON public.conversations USING btree"
    " (organization_id, platform, last_message_at DESC, id DESC)"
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
    """`(válido, definición)` del índice con ese nombre, o `None` si no hay ninguno."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(STATE, [INDEX])
        row = cursor.fetchone()
    return None if row is None else (row[0], row[1])


def create(apps: Any, schema_editor: Any) -> None:
    found = _state(schema_editor)
    _run(schema_editor, *((DROP,) if found and not found[0] else ()), CREATE)
    if _state(schema_editor) != (True, DEFINITION):  # `IF NOT EXISTS` solo mira el nombre
        raise RuntimeError(f"0071: {INDEX} ya existe con otra definición; bórralo y repítela")


def drop(apps: Any, schema_editor: Any) -> None:
    _run(schema_editor, DROP)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("conversations", "0070_backfill_conversation_platform"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddIndex(
                    model_name="conversation",
                    index=models.Index(
                        fields=["organization_id", "platform", "-last_message_at", "-id"],
                        name=INDEX,
                    ),
                ),
            ],
            database_operations=[migrations.RunPython(create, drop)],
        ),
    ]
