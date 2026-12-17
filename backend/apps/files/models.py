"""Metadatos de objetos de una organización (ADR-008 §2); los bytes viven en el storage."""

from django.db import models

from core.db.models import TenantModel, uuid7_primary_key

PURGEABLE = ("message-media", "message-media-out")  # MEDIA-10: lo que caduca (ADR-054 §8)


class File(TenantModel):
    class Purpose(models.TextChoices):
        MESSAGE_MEDIA = "message-media"
        MESSAGE_MEDIA_OUT = "message-media-out"  # F7-09b2: la que sube una persona para enviar
        QUOTE_PDF = "quote-pdf"
        IMPORT = "import"
        AVATAR = "avatar"
        KB = "kb"
        ATTACHMENT = "attachment"

    class ScanStatus(models.TextChoices):
        PENDING = "PENDING"
        CLEAN = "CLEAN"
        INFECTED = "INFECTED"
        ERROR = "ERROR"  # F7-15: sin veredicto tras los reintentos; nunca se sirve

    id = uuid7_primary_key()
    storage_key = models.CharField(max_length=300)
    original_name = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=100)
    size_bytes = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    purpose = models.CharField(max_length=20, choices=Purpose.choices)
    scan_status = models.CharField(max_length=10, choices=ScanStatus.choices, default="PENDING")
    # F7-15: el último intento de antivirus (o su barrido); un `PENDING` sin cambios se rebarre
    scan_checked_at = models.DateTimeField(null=True)
    created_by_user_id = models.UUIDField(null=True)  # FK compuesta a membresías (0004, F2-128)
    created_at = models.DateTimeField(
        db_default=models.Func(function="now", output_field=models.DateTimeField())
    )
    # MEDIA-10 (ADR-054 §8): la purga por antigüedad. Reclamado (`purge_started_at`) ya no se sirve;
    # purgado (`purged_at`), el blob ya no está. La fila queda (`files_purge_guard`, `files.0006`).
    purge_started_at = models.DateTimeField(null=True)
    purged_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "files"
        constraints = [
            models.UniqueConstraint(fields=["organization_id", "storage_key"], name="files_key_uq"),
            models.UniqueConstraint(  # destino de las FK compuestas (F7-09a1b, migración 0002)
                fields=["organization_id", "id"], name="files_org_id_uq"
            ),
        ]
        indexes = [  # MEDIA-10: lo que la purga recorre (`files.0007`, concurrente)
            models.Index(
                fields=["organization_id", "created_at", "id"], name="files_purge_idx",
                condition=models.Q(purged_at__isnull=True, purpose__in=PURGEABLE),
            ),
        ]  # fmt: skip
