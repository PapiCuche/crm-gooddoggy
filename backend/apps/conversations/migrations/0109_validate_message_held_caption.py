"""MEDIA-07b: valida la FK y el `CHECK` que la `0108` dejó `NOT VALID`, con `SHARE UPDATE
EXCLUSIVE` (no impide leer ni escribir) y `lock_timeout` de 5 s. Hacia atrás no hace nada."""

from django.db import migrations

CONSTRAINTS = ("messages_held_for_fk", "messages_held_ck")


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0108_message_held_caption"),
    ]

    operations = [
        migrations.RunSQL(
            ("SET LOCAL lock_timeout = '5s'",)
            + tuple(f"ALTER TABLE public.messages VALIDATE CONSTRAINT {c}" for c in CONSTRAINTS),
            migrations.RunSQL.noop,
        ),
    ]
