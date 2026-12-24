"""MEDIA-04a: valida los `CHECK` que la `0101` dejó `NOT VALID`, con `SHARE UPDATE EXCLUSIVE` (no
impide leer ni escribir) y `lock_timeout` de 5 s. Hacia atrás no hace nada."""

from django.db import migrations

CHECKS = ("message_attachments_failure_ck", "message_attachments_source_ck")


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0101_social_media_source"),
    ]

    operations = [
        migrations.RunSQL(
            ("SET LOCAL lock_timeout = '5s'",)
            + tuple(
                f"ALTER TABLE public.message_attachments VALIDATE CONSTRAINT {c}" for c in CHECKS
            ),
            migrations.RunSQL.noop,
        ),
    ]
