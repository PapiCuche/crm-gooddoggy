"""Lecturas del Inbox, por organización (RLS y `TenantManager`). El permiso y el alcance los aplica
quien las sirve (`HasPermission` y `ScopeFilter`)."""

from typing import Any
from uuid import UUID

from django.conf import settings
from django.db.models import Case, Exists, OuterRef, Q, QuerySet, Subquery, Value, When
from django.utils import timezone

from apps.contacts.models import Contact
from apps.contacts.selectors import is_revoked
from apps.conversations import outbound_media, policy
from apps.conversations.media import EXTENSIONS
from apps.conversations.models import (
    OUTBOUND_MEDIA,
    ChannelAccount,
    Conversation,
    Credential,
    Message,
    MessageAttachment,
    QuickReply,
    QuickReplyCategory,
    Status,
)
from apps.files.models import File

# El archivo de un adjunto `DONE` que se puede servir: el suyo (`message-media`), con el antivirus
# en `CLEAN` (D-F7-04; F7-15: ni `PENDING`, ni `INFECTED`, ni `ERROR`) y un tipo del mapa canónico
# (el de los magic bytes). MEDIA-10: ni uno reclamado por la purga (`retention`).
SERVABLE = Q(purpose="message-media", scan_status="CLEAN", mime_type__in=EXTENSIONS,
             purge_started_at__isnull=True)  # fmt: skip
PURGED = "PURGED"  # MEDIA-10: el archivo se eliminó (o se está eliminando) por antigüedad
# MEDIA-03: los motivos de un `FAILED` que la lista enseña (los del archivo); los del canal, no.
FILE_FAILURES = ("TOO_LARGE", "TYPE_NOT_ALLOWED", "TYPE_MISMATCH", "ENCRYPTED")
# El adjunto que se puede servir: `DONE` y de un mensaje **entrante** o enviado desde la app del
# teléfono (F7-13h) y no eliminado allí (lo del CRM y las notas no, aunque alguien lo dejara en la
# base). La misma regla para la lista (`available`) y la URL.
SERVED = Q(download_status="DONE", message__revoked_at__isnull=True) & (
    Q(message__direction="INBOUND") | Q(message__origin="PHONE_APP")
)
# MEDIA-05: el archivo de un medio **saliente** que se puede servir: el suyo (`message-media-out`,
# nunca un blob entrante ni de otro propósito), con el antivirus en `CLEAN` y un tipo que se envía
# (`outbound_media.TYPES`: JPEG, PNG o PDF). `SERVED` y `SERVABLE` (lo entrante) no cambian.
SENT_FILE = Q(purpose=outbound_media.PURPOSE)
SENDABLE = SENT_FILE & Q(scan_status="CLEAN", mime_type__in=list(outbound_media.TYPES),
                        purge_started_at__isnull=True)  # fmt: skip
# El mensaje: saliente desde el CRM (un eco del teléfono lleva su adjunto, `SERVED`), de un medio,
# con su archivo y no eliminado.
SENT = Q(direction="OUTBOUND", origin="CRM", message_type__in=OUTBOUND_MEDIA,
         file_id__isnull=False, revoked_at__isnull=True)  # fmt: skip
# Sin responder (F6-09): abierta (ni `RESOLVED` ni `CLOSED`) y lo último lo dijo el cliente. Una
# nota interna no cuenta (no toca `last_message_direction`). F7b-14: una respuesta cuenta solo si
# no terminó `FAILED` (`PROVIDER_UNKNOWN` sí cuenta: pudo salir); si ninguna desde el último
# mensaje del cliente pudo llegar, `last_reply_failed`. El índice parcial es el de esta condición.
UNANSWERED = (Q(last_message_direction="INBOUND") | Q(last_reply_failed=True)) & ~Q(
    status__in=["RESOLVED", "CLOSED"]
)


def conversations() -> QuerySet[Conversation]:
    """Las conversaciones, cada una con su cuenta de canal en la misma consulta. El orden lo pone
    el paginador (lo más reciente primero)."""
    return Conversation.objects.select_related("channel_account")


def messages(conversation_id: object, *, notes: bool) -> QuerySet[Message]:
    """Los mensajes de una conversación; las notas internas, solo con `notes=True`."""
    found = Message.objects.filter(conversation_id=conversation_id)
    return found if notes else found.exclude(direction="INTERNAL")


def attachments(message_ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
    """Los adjuntos de esos mensajes, por mensaje, en dos consultas: clase, estado y, solo con
    `DONE` y un archivo `message-media`, su tipo (el de los magic bytes), tamaño y antivirus. Nunca
    la clave, el id de Meta ni el intento. `available`: si la ruta de la URL lo serviría (`SERVED` y
    `SERVABLE`; sin mirar al contacto: eso lo añade quien lo muestra)."""
    found_rows = MessageAttachment.objects.filter(message_id__in=message_ids)
    rows = list(found_rows.annotate(served=SERVED))
    done = [row.file_id for row in rows if row.download_status == "DONE"]
    mine = File.objects.filter(pk__in=done, purpose="message-media")
    shown = mine.annotate(ok=Q(SERVABLE), gone=Q(purge_started_at__isnull=False)).values(
        "id", "mime_type", "size_bytes", "scan_status", "ok", "gone"
    )
    files = {f["id"]: f for f in shown}
    found = {}
    for row in rows:
        file = files.get(row.file_id) or {}
        found[row.message_id] = {
            "id": row.pk, "kind": row.kind,
            "status": PURGED if file.get("gone") else row.download_status,
            "mime_type": file.get("mime_type"), "size_bytes": file.get("size_bytes"),
            "scan_status": file.get("scan_status"),
            "available": bool(row.served and file.get("ok")),
            "failure_code": row.failure_code if row.failure_code in FILE_FAILURES else None,
        }  # fmt: skip
    return found


def servable(conversation_id: UUID, attachment_id: UUID) -> tuple[MessageAttachment, File] | None:
    """El adjunto de esa conversación que se puede servir (`SERVED`) y su archivo (`SERVABLE`), o
    `None` por cualquier otra razón (sin distinguir cuál)."""
    row = MessageAttachment.objects.filter(
        SERVED, pk=attachment_id, message__conversation_id=conversation_id
    ).first()
    file = None if row is None else File.objects.filter(SERVABLE, pk=row.file_id).first()
    return None if row is None or file is None else (row, file)


def sent(page: list[Message]) -> dict[UUID, dict[str, Any]]:
    """MEDIA-05: el archivo de cada medio saliente de la página, con la forma de `attachments` y
    el id **del mensaje** (su ruta es `…/messages/{id}/file/url/`): una consulta, ninguna sin
    salientes. Solo un archivo `message-media-out` se describe; `available`, la regla de
    `sent_file` (sin mirar al contacto ni al blob)."""
    mine = [m for m in page if m.direction == "OUTBOUND" and m.origin == "CRM" and m.file_id
            and m.message_type in OUTBOUND_MEDIA and m.revoked_at is None]  # fmt: skip
    wanted = File.objects.filter(SENT_FILE, pk__in={m.file_id for m in mine})
    files = {f.pk: f for f in wanted.annotate(ok=SENDABLE)} if mine else {}
    found = {}
    for message in mine:
        file = files.get(message.file_id)
        if file is None:  # de otro propósito: ni se describe
            continue
        found[message.pk] = {
            "id": message.pk, "kind": message.message_type,
            "status": PURGED if file.purge_started_at else "DONE",
            "mime_type": file.mime_type, "size_bytes": file.size_bytes,
            "scan_status": file.scan_status, "failure_code": None,
            "available": file.ok and outbound_media.TYPES[file.mime_type] == message.message_type,
        }  # fmt: skip
    return found


def sent_file(conversation_id: UUID, message_id: UUID) -> tuple[str, File] | None:
    """MEDIA-05: la clase y el archivo del medio saliente de esa conversación que se puede servir
    (`SENT` y `SENDABLE`, con el tipo de su mensaje, como el reclamo del envío), o `None` por
    cualquier otra razón (sin distinguir cuál)."""
    row = Message.objects.filter(SENT, pk=message_id, conversation_id=conversation_id).first()
    file = None if row is None else File.objects.filter(SENDABLE, pk=row.file_id).first()
    if row is None or file is None or outbound_media.TYPES[file.mime_type] != row.message_type:
        return None
    return row.message_type, file


def channel_accounts() -> QuerySet[ChannelAccount]:
    """Las cuentas de canal vivas, cada una con `token_last_four` (el final de su credencial viva,
    `NULL` si no la tiene), su caducidad (F7b-12b: `token_expires_at` y `token_expiry`, `UNKNOWN`
    sin leer, `NEVER` leída y sin fecha, `AT` con fecha; `NULL` sin credencial viva) y
    `has_standby_conversations` (alguna conversación no cerrada de la cuenta en `standby`, ADR-035
    §4) en la misma consulta. Nunca se anota nada más de la credencial."""
    live = Credential.objects.filter(
        pk=OuterRef("credential_id"), owner_id=OuterRef("pk"), revoked_at__isnull=True
    )  # viva y de esta cuenta: una credencial ajena no se enseña
    expiry = Case(
        When(expiry_checked_at__isnull=True, then=Value("UNKNOWN")),
        When(expires_at__isnull=True, then=Value("NEVER")),
        default=Value("AT"),
    )  # `credentials_expiry_ck`: sin leer no hay fecha, así que `AT` siempre la trae
    standby = Conversation.objects.filter(
        channel_account_id=OuterRef("pk"), standby_since__isnull=False
    ).exclude(status=Status.CLOSED)
    found: QuerySet[ChannelAccount] = ChannelAccount.objects.filter(deleted_at__isnull=True)
    return found.annotate(
        token_last_four=Subquery(live.values("last_four")[:1]),
        token_expires_at=Subquery(live.values("expires_at")[:1]),
        token_expiry=Subquery(live.annotate(state=expiry).values("state")[:1]),
        has_standby_conversations=Exists(standby),
    )


def managed_quick_reply_categories() -> QuerySet[QuickReplyCategory]:
    """Las categorías no borradas, activas o no (F6-08a4). El orden, la paginación."""
    return QuickReplyCategory.objects.filter(deleted_at__isnull=True)


def managed_quick_replies() -> QuerySet[QuickReply]:
    """Las respuestas rápidas no borradas, activas o no (F6-08a3). El orden, la paginación."""
    return QuickReply.objects.filter(deleted_at__isnull=True)


def messaging_decision(
    convo: Conversation,
    *,
    account: ChannelAccount | None = None,
    alias: str | None = None,
    purpose: str = policy.CUSTOMER_REPLY,
    sender: str = "SYSTEM",
) -> policy.PolicyDecision:
    """La decisión de `policy.evaluate` para escribir ahora en la conversación, con los hechos de
    esta organización (RLS): la cuenta de la conversación, su contacto y `last_inbound_at`. Un
    contacto o una cuenta que no se ven niegan (cerrado ante la duda). Con `alias`, en la
    transacción de quien llama (el comando que ya bloqueó la conversación); con `account`, la que
    ya leyó (y bloqueó) quien llama. `purpose`: para qué se escribe (`policy.PURPOSES`); una
    respuesta al cliente consulta el consentimiento solo si saldría con la etiqueta Human Agent
    (`policy.taggable`, F7b-05d): WhatsApp y una ventana abierta, nunca. `sender`: quién
    escribe; solo una persona (`USER`) puede usar la etiqueta, y solo con
    `META_HUMAN_AGENT_APPROVED`."""
    accounts, contacts = ChannelAccount.objects, Contact.objects
    if alias is not None:
        accounts, contacts = accounts.using(alias), contacts.using(alias)  # type: ignore[assignment]
    account = account or accounts.filter(pk=convo.channel_account_id).first()
    blocked = contacts.filter(pk=convo.contact_id).values_list("is_blocked", flat=True).first()
    platform = "" if account is None else account.platform
    approved, now = settings.META_HUMAN_AGENT_APPROVED, timezone.now()
    tag = policy.taggable(  # fuera de la ventana, la baja la niega; si no, ni se consulta
        platform=platform, purpose=purpose, sender=sender, human_agent_approved=approved,
        last_inbound_at=convo.last_inbound_at, now=now,
    )  # fmt: skip
    revoked = (purpose != policy.CUSTOMER_REPLY or tag) and is_revoked(
        convo.contact_id, policy.CONSENT_CHANNELS.get(platform, "ANY"),
        policy.PURPOSES.get(purpose, purpose), alias=alias,
    )  # fmt: skip
    return policy.evaluate(
        conversation_status=convo.status,
        platform=platform,
        account_status="" if account is None else account.status,
        account_deleted=account is None or account.deleted_at is not None,
        contact_blocked=blocked is not False,  # sin contacto visible: bloqueado
        last_inbound_at=convo.last_inbound_at,
        now=now,
        purpose=purpose,
        revoked=revoked,
        sender=sender,
        human_agent_approved=approved,
    )


def quick_replies(search: str = "") -> QuerySet[QuickReply]:
    """Las respuestas rápidas que se usan (F6-08a2): activas y vivas, en una categoría activa y
    viva, con su categoría. `search` (ya limpio, en minúsculas) busca en el atajo, el título y el
    texto. El orden lo pone la paginación (ADR-016)."""
    found = QuickReply.objects.filter(
        is_active=True, deleted_at__isnull=True,
        category__is_active=True, category__deleted_at__isnull=True,
    ).select_related("category")  # fmt: skip
    if search:
        found = found.filter(
            Q(shortcut__contains=search) | Q(title__icontains=search) | Q(body__icontains=search)
        )
    return found
