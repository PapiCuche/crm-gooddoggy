"""MEDIA-04a (ADR-054 §3): el adjunto de Instagram o Messenger guarda la URL de la CDN **sellada**
(`source_url_sealed`, `core.sealed`) en lugar del id de Meta, y solo mientras está abierto.

- `external_media_id` admite NULL; `source_url_sealed` (bytea) nueva y sin valor por omisión.
- `message_attachments_source_ck`: nunca los dos; abierto (`PENDING`, `DOWNLOADING`), uno de ellos;
  cerrado, sin URL. `message_attachments_failure_ck` admite `HOST_NOT_ALLOWED`.
- El disparador `message_attachments_advance` (`0026`): un adjunto también nace `FAILED`
  `HOST_NOT_ALLOWED` sin id ni URL (la URL que no vale no se guarda); la URL sellada no se pone ni
  se cambia tras el alta; al pasar a `DONE`, `FAILED` o `EXPIRED` la borra él mismo, también para
  la imagen anterior. `crm_app` no tiene `UPDATE` sobre la columna: solo el disparador la vacía.

Solo catálogo, con `lock_timeout` de 5 s; los `CHECK` van `NOT VALID` y los valida la `0102`.
Desplegar y volver atrás (ADR-033 §7): la imagen anterior escribe siempre el id y nunca la URL, y
cierra un adjunto social (su reclamo solo admite WhatsApp: `CHANNEL_UNAVAILABLE`) con la URL que
borra el disparador. Hacia atrás: se niega si ya hay un adjunto sin id (nada se pierde callado)."""

import importlib
from typing import Any

from django.db import migrations, models

CLOCK = importlib.import_module(
    "apps.conversations.migrations.0022_message_attachments_claim_clock"
)
BEFORE = importlib.import_module(
    "apps.conversations.migrations.0026_message_attachments_clock_forward"
)
DOCS = importlib.import_module("apps.conversations.migrations.0090_inbound_documents")
# La condición del alta en `0026`: lo que va entre el `IF TG_OP = 'INSERT'` y su `RAISE`.
BORN = BEFORE.NEW.split("    IF TG_OP = 'INSERT' THEN\n", 1)[-1].split("            RAISE", 1)[0]
BORN_NOW = """        -- 0101: o nace FAILED HOST_NOT_ALLOWED, sin id ni URL (la URL no valía).
        IF NOT ((NEW.download_status = 'PENDING' AND NEW.failure_code IS NULL)
                OR (NEW.download_status = 'FAILED' AND NEW.failure_code = 'HOST_NOT_ALLOWED'
                    AND NEW.external_media_id IS NULL AND NEW.source_url_sealed IS NULL))
           OR NEW.attempts <> 0 OR NEW.attempt_id IS NOT NULL
           OR NEW.lease_until IS NOT NULL OR NEW.not_before IS NOT NULL
           OR NEW.file_id IS NOT NULL THEN
"""
END = "    RETURN NEW;\nEND\n"
SEALED = """    -- 0101: la URL sellada no se pone ni se cambia tras el alta, y se borra al cerrar.
    IF NEW.source_url_sealed IS NOT NULL
       AND NEW.source_url_sealed IS DISTINCT FROM OLD.source_url_sealed THEN
        RAISE EXCEPTION 'message_attachments_advance: la URL sellada no cambia'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.download_status IN ('DONE', 'FAILED', 'EXPIRED') THEN
        NEW.source_url_sealed := NULL;
    END IF;
"""
if (
    BEFORE.NEW.count(BORN) != 1
    or BEFORE.NEW.count(END) != 1
    or not BORN.endswith("OR NEW.file_id IS NOT NULL OR NEW.failure_code IS NOT NULL THEN\n")
):
    raise RuntimeError("0101: el cuerpo de 0026 no es el esperado")
NEW = BEFORE.NEW.replace(BORN, BORN_NOW).replace(END, SEALED + END)
TABLE = "public.message_attachments"
OPEN_MEDIA = models.Q(download_status__in=("PENDING", "DOWNLOADING"))
FAILURE = DOCS.failure_ck((*DOCS.FAILURES, "ENCRYPTED", "HOST_NOT_ALLOWED"))
SOURCE = models.CheckConstraint(
    condition=(
        (models.Q(external_media_id__isnull=True) | models.Q(source_url_sealed__isnull=True))
        & (
            ~OPEN_MEDIA
            | models.Q(external_media_id__isnull=False)
            | models.Q(source_url_sealed__isnull=False)
        )
        & (OPEN_MEDIA | models.Q(source_url_sealed__isnull=True))
    ),  # fmt: skip
    name="message_attachments_source_ck",
)


def forward(apps: Any, editor: Any) -> None:
    model = apps.get_model("conversations", "messageattachment")
    editor.execute(
        f"ALTER TABLE {TABLE} DROP CONSTRAINT {FAILURE.name}, "
        f"ADD {FAILURE.constraint_sql(model, editor)} NOT VALID, "
        f"ADD {SOURCE.constraint_sql(model, editor)} NOT VALID"
    )


def backward(apps: Any, editor: Any) -> None:
    model = apps.get_model("conversations", "messageattachment")
    old = DOCS.failure_ck((*DOCS.FAILURES, "ENCRYPTED"))
    editor.execute(
        f"ALTER TABLE {TABLE} DROP CONSTRAINT {SOURCE.name}, DROP CONSTRAINT {FAILURE.name}, "
        f"ADD {old.constraint_sql(model, editor)}"
    )


def refuse(apps: Any, editor: Any) -> None:
    """Hacia atrás, lo primero: un adjunto sin id de Meta no cabría en la columna `NOT NULL`."""
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")
        if not cursor.fetchone()[0]:
            raise RuntimeError("conversations 0101: run as crm_migrator with BYPASSRLS")
        cursor.execute(
            "SELECT count(*) FROM public.message_attachments WHERE external_media_id IS NULL"
        )
        count = cursor.fetchone()[0]
    if count:
        raise RuntimeError(f"conversations 0101: {count} attachments without a Meta media id")


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0100_coexistence_sync_open"),
    ]

    operations = [
        migrations.RunSQL("SET LOCAL lock_timeout = '5s'", migrations.RunSQL.noop),
        migrations.AlterField(
            model_name="messageattachment",
            name="external_media_id",
            field=models.CharField(max_length=30, null=True),
        ),
        migrations.AddField(
            model_name="messageattachment",
            name="source_url_sealed",
            field=models.BinaryField(editable=False, null=True),
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveConstraint(model_name="messageattachment", name=FAILURE.name),
                migrations.AddConstraint(model_name="messageattachment", constraint=FAILURE),
                migrations.AddConstraint(model_name="messageattachment", constraint=SOURCE),
            ],
            database_operations=[migrations.RunPython(forward, backward)],
        ),
        migrations.RunPython(CLOCK._swap(BEFORE.NEW, NEW), CLOCK._swap(NEW, BEFORE.NEW)),
        migrations.RunPython(migrations.RunPython.noop, refuse),
    ]
