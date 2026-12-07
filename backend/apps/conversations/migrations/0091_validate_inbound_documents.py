"""MEDIA-03: valida los `CHECK` que la `0090` dejó `NOT VALID`, con `SHARE UPDATE EXCLUSIVE` (no
impide leer ni escribir) y `lock_timeout` de 5 s. Hacia atrás no hace nada."""

from django.db import migrations

CHECKS = (
    ("message_attachments", "message_attachments_values_ck"),
    ("message_attachments", "message_attachments_failure_ck"),
    ("messages", "messages_file_ck"),
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0090_inbound_documents"),
    ]

    operations = [
        migrations.RunSQL(
            ("SET LOCAL lock_timeout = '5s'",)
            + tuple(f"ALTER TABLE public.{t} VALIDATE CONSTRAINT {name}" for t, name in CHECKS),
            migrations.RunSQL.noop,
        ),
    ]
