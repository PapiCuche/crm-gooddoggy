"""MEDIA-10 (#1272): `files_purge_idx`, lo que la purga recorre por organización y antigüedad (solo
`message-media` y `message-media-out` sin purgar). Mismo patrón que `conversations.0085`: **no
atómica**, `CREATE INDEX CONCURRENTLY` con `lock_timeout` de 5 s (no impide leer ni escribir); un
índice `INVALID` de un intento anterior se borra antes, uno válido se reutiliza y uno con ese nombre
y otra definición hace fallar la migración. Hacia atrás, `DROP INDEX CONCURRENTLY`."""

from typing import Any

from django.db import migrations, models

INDEX = "files_purge_idx"
STATE = (
    "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i JOIN pg_class c"
    " ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = 'public' AND c.relname = %s"
)
CREATE = (
    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON public.files"
    " (organization_id, created_at, id) WHERE purged_at IS NULL"
    " AND purpose IN ('message-media', 'message-media-out')"
)
DEFINITION = (
    f"CREATE INDEX {INDEX} ON public.files USING btree (organization_id, created_at, id)"
    " WHERE ((purged_at IS NULL) AND ((purpose)::text = ANY ((ARRAY['message-media'::character"
    " varying, 'message-media-out'::character varying])::text[])))"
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
        raise RuntimeError(f"files 0007: {INDEX} ya existe con otra definición; bórralo y repítela")


def drop(apps: Any, schema_editor: Any) -> None:
    _run(schema_editor, DROP)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("files", "0006_purge"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddIndex(
                    model_name="file",
                    index=models.Index(
                        condition=models.Q(
                            ("purged_at__isnull", True),
                            ("purpose__in", ("message-media", "message-media-out")),
                        ),
                        fields=["organization_id", "created_at", "id"],
                        name=INDEX,
                    ),
                ),
            ],
            database_operations=[migrations.RunPython(create, drop)],
        ),
    ]
