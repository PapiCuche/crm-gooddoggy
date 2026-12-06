"""F7-13j2: índice parcial de lo que no es historial ni nota, `(organization_id, conversation_id)
WHERE origin <> 'HISTORY' AND direction <> 'INTERNAL'`. Con él, la comprobación que la `0086` añade
a `messages_history_guard` («la conversación no tiene nada vivo») es una búsqueda en el índice por
cada fila importada, no un recorrido de todos los mensajes de la conversación del historial.

Mismo patrón que `automations` 0003: **no atómica**, `CREATE INDEX CONCURRENTLY` con
`lock_timeout` de 5 s (no impide leer ni escribir); un índice `INVALID` de un intento anterior se
borra antes, uno válido se reutiliza y uno con ese nombre y otra definición hace fallar la
migración. Solo un índice: la imagen anterior sigue escribiendo igual. Hacia atrás,
`DROP INDEX CONCURRENTLY`."""

from typing import Any

from django.db import migrations, models

INDEX = "messages_live_conversation_idx"
STATE = (
    "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i JOIN pg_class c"
    " ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = 'public' AND c.relname = %s"
)
CREATE = (
    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON public.messages"
    " (organization_id, conversation_id) WHERE origin <> 'HISTORY' AND direction <> 'INTERNAL'"
)
DEFINITION = (
    f"CREATE INDEX {INDEX} ON public.messages USING btree (organization_id, conversation_id)"
    " WHERE (((origin)::text <> 'HISTORY'::text) AND ((direction)::text <> 'INTERNAL'::text))"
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
        raise RuntimeError(f"0085: {INDEX} ya existe con otra definición; bórralo y repítela")


def drop(apps: Any, schema_editor: Any) -> None:
    _run(schema_editor, DROP)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("conversations", "0084_coexistence_limits"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddIndex(
                    model_name="message",
                    index=models.Index(
                        condition=models.Q(
                            models.Q(("origin", "HISTORY"), _negated=True),
                            models.Q(("direction", "INTERNAL"), _negated=True),
                        ),
                        fields=["organization_id", "conversation"],
                        name=INDEX,
                    ),
                ),
            ],
            database_operations=[migrations.RunPython(create, drop)],
        ),
    ]
