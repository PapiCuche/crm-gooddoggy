"""F7-13j2: valida `messages_hist_prefix_ck`, que la `0085` dejó `NOT VALID`. `VALIDATE CONSTRAINT`
toma `SHARE UPDATE EXCLUSIVE` sobre `messages` (no impide leer ni escribir; sí otro cambio de
esquema a la vez) y recorre la tabla; `lock_timeout` de 5 s. Hacia atrás no hace nada."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0085_history_queue_and_guards"),
    ]

    operations = [
        migrations.RunSQL(
            (
                "SET LOCAL lock_timeout = '5s'",
                "ALTER TABLE public.messages VALIDATE CONSTRAINT messages_hist_prefix_ck",
            ),
            migrations.RunSQL.noop,
        ),
    ]
