"""MEDIA-03 (ADR-054 D-MEDIA-05, C7): el PDF que manda el cliente por WhatsApp va en su adjunto.

- `message_attachments_values_ck`: `kind` admite `DOCUMENT`.
- `message_attachments_failure_ck`: el código `ENCRYPTED` (un PDF cifrado no se guarda: el
  antivirus no lo puede revisar entero).
- `messages_file_ck`: un `DOCUMENT` **entrante** sin `file_id` (su archivo está en el adjunto).
  Un `DOCUMENT` saliente sigue llevando su archivo, y uno sin archivo que no sea entrante sigue
  prohibido.

Solo catálogo con `lock_timeout` de 5 s: los `CHECK` nuevos van `NOT VALID` (los valida la `0091`
sin impedir leer ni escribir). Los `CHECK` se escriben desde la definición del modelo. Desplegar y
volver atrás (ADR-033 §7): cada `CHECK` es más ancho que el anterior, así que todo lo que escribe la
imagen anterior lo cumple. Hacia atrás: se niega si ya hay un documento entrante o un `ENCRYPTED`
(no se pierde nada en silencio)."""

from typing import Any

from django.db import migrations, models

TABLES = {"message": "public.messages", "messageattachment": "public.message_attachments"}
STATUSES = ("PENDING", "DOWNLOADING", "DONE", "FAILED", "EXPIRED")
FAILURES = (
    "TOKEN_INVALID", "CHANNEL_UNAVAILABLE", "UNAVAILABLE", "TOO_LARGE", "TYPE_NOT_ALLOWED",
    "TYPE_MISMATCH",
)  # fmt: skip


def values_ck(kinds: tuple[str, ...]) -> models.CheckConstraint:
    return models.CheckConstraint(
        condition=models.Q(
            kind__in=kinds,
            download_status__in=STATUSES,
            external_media_id__regex=r"^[0-9]{5,30}$",
            attempts__lte=5,
        ),
        name="message_attachments_values_ck",
    )


def failure_ck(codes: tuple[str, ...]) -> models.CheckConstraint:
    return models.CheckConstraint(
        condition=models.Q(
            download_status="FAILED", failure_code__isnull=False, failure_code__in=codes
        )
        | (~models.Q(download_status="FAILED") & models.Q(failure_code__isnull=True)),
        name="message_attachments_failure_ck",
    )


def file_ck(inbound_document: bool) -> models.CheckConstraint:
    condition = (
        models.Q(
            file_id__isnull=False, direction="OUTBOUND", message_type__in=("IMAGE", "DOCUMENT")
        )
        | (
            models.Q(file_id__isnull=True)
            & ~models.Q(message_type="DOCUMENT")
            & ~models.Q(direction="OUTBOUND", message_type="IMAGE")
        )
        | models.Q(file_id__isnull=True, origin="PHONE_APP", message_type="IMAGE")
    )
    if inbound_document:
        condition |= models.Q(file_id__isnull=True, direction="INBOUND", message_type="DOCUMENT")
    return models.CheckConstraint(condition=condition, name="messages_file_ck")


KINDS = ("IMAGE", "AUDIO", "VIDEO", "STICKER")
# `messages` antes que `message_attachments`: el mismo orden en que escribe `record_inbound`, así
# la migración no se interbloquea con un webhook entrante en vivo.
BEFORE = {
    "message": (file_ck(False),),
    "messageattachment": (values_ck(KINDS), failure_ck(FAILURES)),
}
AFTER = {
    "message": (file_ck(True),),
    "messageattachment": (values_ck((*KINDS, "DOCUMENT")), failure_ck((*FAILURES, "ENCRYPTED"))),
}


def _swap(apps: Any, editor: Any, new: dict[str, Any], tail: str) -> None:
    editor.execute("SET LOCAL lock_timeout = '5s'")
    editor.execute(f"LOCK TABLE {', '.join(TABLES[name] for name in new)} IN ACCESS EXCLUSIVE MODE")
    for name, constraints in new.items():
        model = apps.get_model("conversations", name)
        for constraint in constraints:
            sql = constraint.constraint_sql(model, editor)
            editor.execute(
                f"ALTER TABLE {TABLES[name]} DROP CONSTRAINT {constraint.name}, ADD {sql}{tail}"
            )


def forward(apps: Any, editor: Any) -> None:
    _swap(apps, editor, AFTER, " NOT VALID")


def backward(apps: Any, editor: Any) -> None:
    """Hacia atrás: un documento entrante o un `ENCRYPTED` dejarían de cumplir; se niega."""
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")
        if not cursor.fetchone()[0]:
            raise RuntimeError(
                "conversations 0090: run as crm_migrator with BYPASSRLS (RLS hides rows)"
            )
        cursor.execute(
            "SELECT (SELECT count(*) FROM public.message_attachments WHERE kind = 'DOCUMENT'"
            " OR failure_code = 'ENCRYPTED') + (SELECT count(*) FROM public.messages"
            " WHERE direction = 'INBOUND' AND message_type = 'DOCUMENT')"
        )
        count = cursor.fetchone()[0]
    if count:
        raise RuntimeError(f"conversations 0090: {count} inbound documents or encrypted PDFs")
    _swap(apps, editor, BEFORE, "")


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0089_coexistence_sync_deadlines"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                op
                for name, constraints in AFTER.items()
                for constraint in constraints
                for op in (
                    migrations.RemoveConstraint(model_name=name, name=constraint.name),
                    migrations.AddConstraint(model_name=name, constraint=constraint),
                )
            ],
        ),
        migrations.RunPython(forward, backward),
    ]
