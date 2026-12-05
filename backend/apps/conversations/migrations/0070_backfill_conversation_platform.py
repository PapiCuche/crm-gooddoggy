"""F6-PERF-01 (#1157): rellena `conversations.platform` de las filas de antes de la `0069` (y de las
que la imagen anterior actualizó sin tocar la cuenta) y después la ata:

1. Por tandas de `BATCH`, cada una en su transacción, con `lock_timeout` de 5 s y sus filas
   bloqueadas (`FOR NO KEY UPDATE`). La red la pone el disparador de la `0069`; esta migración solo
   le pide que la mire (`SET platform = NULL` sobre una fila que aún no la tiene).
2. El CHECK `conversations_platform_ck` (`platform IS NOT NULL`), `NOT VALID` (un bloqueo breve,
   sin recorrer la tabla) y luego `VALIDATE` de él y de la FK `conversations_platform_fk` de la
   `0069` (`SHARE UPDATE EXCLUSIVE`: lecturas y escrituras siguen). Tras el paso 1 ninguna fila
   vuelve a quedar en `NULL`: un `INSERT` o un cambio de cuenta los rellena el disparador, y un
   `UPDATE` de otras columnas no toca la red.

Necesita BYPASSRLS (crm_migrator): solo corre al migrar, nunca desde la aplicación. Se puede
repetir. **No atómica**, como la `0068`; hacia atrás, quita el CHECK (los datos quedan)."""

from typing import Any

from django.db import migrations, transaction

BATCH = 1000
PICK = (
    "SELECT id FROM public.conversations WHERE id > %s AND platform IS NULL"
    " ORDER BY id LIMIT %s FOR NO KEY UPDATE"
)
FILL = "UPDATE public.conversations SET platform = NULL WHERE id = ANY(%s) AND platform IS NULL"
CHECK = "conversations_platform_ck"
EXISTS = (
    "SELECT 1 FROM pg_constraint WHERE conrelid = 'public.conversations'::regclass AND conname = %s"
)
ADD = (
    f"ALTER TABLE public.conversations ADD CONSTRAINT {CHECK} CHECK (platform IS NOT NULL)"
    " NOT VALID"
)
VALIDATE = (
    f"ALTER TABLE public.conversations VALIDATE CONSTRAINT {CHECK}",
    "ALTER TABLE public.conversations VALIDATE CONSTRAINT conversations_platform_fk",
)


def fill(apps: Any, schema_editor: Any) -> None:
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        cursor.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")
        if not cursor.fetchone()[0]:
            raise RuntimeError(
                "conversations 0070: run as crm_migrator with BYPASSRLS (RLS hides rows)"
            )
    last = "00000000-0000-0000-0000-000000000000"
    while True:
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '5s'")
            cursor.execute(PICK, [last, BATCH])
            ids = [row[0] for row in cursor.fetchall()]
            if not ids:
                break
            cursor.execute(FILL, [ids])
            last = str(ids[-1])
    with connection.cursor() as cursor:
        cursor.execute("SET lock_timeout = '5s'")
        try:
            cursor.execute(EXISTS, [CHECK])
            if cursor.fetchone() is None:
                cursor.execute(ADD)
            for step in VALIDATE:
                cursor.execute(step)
        finally:
            cursor.execute("RESET lock_timeout")


def unfill(apps: Any, schema_editor: Any) -> None:
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET lock_timeout = '5s'")
        try:
            cursor.execute(f"ALTER TABLE public.conversations DROP CONSTRAINT IF EXISTS {CHECK}")
        finally:
            cursor.execute("RESET lock_timeout")


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("conversations", "0069_conversation_platform"),
    ]

    operations = [
        migrations.RunPython(fill, unfill),
    ]
