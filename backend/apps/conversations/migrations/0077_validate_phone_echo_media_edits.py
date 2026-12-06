"""F7-13h: valida los `CHECK` que la `0076` dejó `NOT VALID`, con `SHARE UPDATE EXCLUSIVE` (no
impide leer ni escribir) y `lock_timeout` de 5 s. Hacia atrás no hace nada."""

from django.db import migrations

CHECKS = ("messages_file_ck", "messages_unsupported_ck", "messages_phone_change_ck")


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0076_phone_echo_media_edits"),
    ]

    operations = [
        migrations.RunSQL(
            ("SET LOCAL lock_timeout = '5s'",)
            + tuple(f"ALTER TABLE public.messages VALIDATE CONSTRAINT {name}" for name in CHECKS),
            migrations.RunSQL.noop,
        ),
    ]
