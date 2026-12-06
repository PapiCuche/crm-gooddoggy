"""F7-13i: valida `channel_accounts_contacts_ck`, que la `0080` dejó `NOT VALID`. `VALIDATE
CONSTRAINT` toma `SHARE UPDATE EXCLUSIVE`, que no impide leer ni escribir; con `lock_timeout` de
5 s. Hacia atrás no hace nada: la `0080` quita el `CHECK`."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0080_contacts_sync_state"),
    ]

    operations = [
        migrations.RunSQL(
            (
                "SET LOCAL lock_timeout = '5s'",
                "ALTER TABLE public.channel_accounts"
                " VALIDATE CONSTRAINT channel_accounts_contacts_ck",
            ),
            migrations.RunSQL.noop,
        ),
    ]
