"""F7-13g: valida los `CHECK` que la `0074` dejó `NOT VALID`. `VALIDATE CONSTRAINT` toma
`SHARE UPDATE EXCLUSIVE`, que no impide leer ni escribir; con `lock_timeout` de 5 s para
conseguirlo (atómica: si no lo consigue, no valida ninguno y se puede repetir). Hacia atrás no
hace nada: la `0074` vuelve a los `CHECK` anteriores."""

from django.db import migrations

CHECKS = (
    "messages_sender_ck", "messages_unsupported_ck", "messages_contact_ck", "messages_internal_ck",
    "messages_sender_user_ck", "messages_origin_ck", "messages_phone_alert_ck",
)  # fmt: skip


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0074_message_echoes"),
    ]

    operations = [
        migrations.RunSQL(
            ("SET LOCAL lock_timeout = '5s'",)
            + tuple(f"ALTER TABLE public.messages VALIDATE CONSTRAINT {name}" for name in CHECKS),
            migrations.RunSQL.noop,
        ),
    ]
