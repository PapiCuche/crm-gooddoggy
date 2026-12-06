"""F7-13j: valida `channel_accounts_history_ck`, que la `0078` dejó `NOT VALID`. `VALIDATE
CONSTRAINT` toma `SHARE UPDATE EXCLUSIVE`, que no impide leer ni escribir; con `lock_timeout` de
5 s. Hacia atrás no hace nada: la `0078` quita el `CHECK`."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0078_history_import"),
    ]

    operations = [
        migrations.RunSQL(
            (
                "SET LOCAL lock_timeout = '5s'",
                "ALTER TABLE public.channel_accounts"
                " VALIDATE CONSTRAINT channel_accounts_history_ck",
            ),
            migrations.RunSQL.noop,
        ),
    ]
