"""MEDIA-07b (#1459, ADR-054 §4): `messages.held_for_id`, el adjunto por el que espera el pie de
foto que Instagram y Messenger no llevan en el adjunto (sale como un segundo mensaje tras
aceptarse).

- La columna nace nula (solo catálogo). FK compuesta `(organization_id, held_for_id)` a
  `messages (organization_id, id)`: el adjunto es de la misma organización.
- `messages_held_ck`: retenido, solo un texto saliente `QUEUED` o `FAILED` y nunca el propio
  mensaje; así ningún reclamo (tampoco el de la imagen anterior) lo pasa a `SENDING`.
- `crm_app` actualiza la columna (`GRANT UPDATE`): liberarlo la vacía.

`messages` es la tabla más grande: FK y `CHECK` nacen `NOT VALID` con `lock_timeout` de 5 s y la
`0107` los valida. Desplegar y volver atrás (ADR-033 §7): la imagen anterior nunca escribe la
columna. Hacia atrás se niega mientras quede un pie retenido en cola (saldría sin su adjunto)."""

from typing import Any

from django.conf import settings
from django.db import migrations, models

TABLE = "public.messages"
LOCK = "SET LOCAL lock_timeout = '5s'"
FK = "messages_held_for_fk"
HELD_CK = models.CheckConstraint(  # el mismo del modelo
    condition=models.Q(held_for_id__isnull=True)
    | (
        models.Q(direction="OUTBOUND", message_type="TEXT")
        & models.Q(delivery_status__in=("QUEUED", "FAILED"))
        & ~models.Q(held_for_id=models.F("id"))
    ),
    name="messages_held_ck",
)
HELD = "SELECT 1 FROM public.messages WHERE held_for_id IS NOT NULL AND delivery_status = 'QUEUED'"


def forward(apps: Any, editor: Any) -> None:
    model = apps.get_model("conversations", "Message")
    role = editor.quote_name(settings.DB_APP_ROLE)
    editor.execute(LOCK)
    editor.execute(f"ALTER TABLE {TABLE} ADD COLUMN held_for_id uuid NULL")
    editor.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT {FK} FOREIGN KEY (organization_id, held_for_id) "
        f"REFERENCES {TABLE} (organization_id, id) NOT VALID"
    )
    editor.execute(f"ALTER TABLE {TABLE} ADD {HELD_CK.constraint_sql(model, editor)} NOT VALID")
    editor.execute(f"GRANT UPDATE (held_for_id) ON {TABLE} TO {role}")


def backward(apps: Any, editor: Any) -> None:
    role = editor.quote_name(settings.DB_APP_ROLE)
    editor.execute(LOCK)
    with editor.connection.cursor() as cursor:
        cursor.execute(HELD + " LIMIT 1")
        if cursor.fetchone() is not None:
            raise RuntimeError("hay pies de foto retenidos en cola: no se puede volver atrás")
    editor.execute(f"REVOKE UPDATE (held_for_id) ON {TABLE} FROM {role}")
    editor.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT {HELD_CK.name}")
    editor.execute(f"ALTER TABLE {TABLE} DROP COLUMN held_for_id")  # con ella, la FK


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0105_social_ingress_arrival_ids"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="message",
                    name="held_for_id",
                    field=models.UUIDField(blank=True, null=True),
                ),
                migrations.AddConstraint(model_name="message", constraint=HELD_CK),
            ],
        ),
        migrations.RunPython(forward, backward),
    ]
