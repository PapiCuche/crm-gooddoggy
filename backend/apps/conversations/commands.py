"""Comandos del Inbox (F6-01c; E06, 02 §E.6, ADR-007, 010): el único escritor de las tablas.

Solo la API (F6-02) los importa (contrato de import-linter) y comprueba el permiso de la ruta
antes de leer; los que reciben el id de una conversación en nombre de una persona (`record_outbound`
y `add_note`) comprueban además, sobre la conversación ya bloqueada, el permiso y su alcance
(`Visible`): lo desconocido y lo que queda fuera del alcance dan el mismo `DoesNotExist`. Los demás
(un mensaje entrante, una apertura, el estado de entrega que informa el canal) los llama el canal o
el despachador con su contexto. Validan los tipos exactos (`ValueError`, nunca `TypeError` ni
`IntegrityError`) y auditan solo identificadores, estados y longitudes: **ningún texto de mensaje**
llega a la auditoría. La organización sale siempre del contexto, nunca de un dato recibido. Cada
uno es idempotente donde el mundo reintenta (un webhook repetido, un envío reenviado): la clave es
`external_message_id` o `client_message_id`.

Crear una conversación bloquea el contacto (`FOR NO KEY UPDATE`): dos mensajes entrantes a la vez
de un mismo contacto se serializan y la segunda encuentra la conversación de la primera; el índice
parcial único de la base es la red de seguridad. Un estado de entrega tardío o repetido no
retrocede el mensaje y no es un error (ADR-010, §E.6).
"""

import datetime as dt
import re
import secrets
import unicodedata
from typing import Any, NamedTuple
from uuid import UUID, uuid5

from django.conf import settings
from django.db import IntegrityError, connections, transaction
from django.db.models import Exists, F, Max, Q
from django.utils import timezone

from apps.access.selectors import (
    AccessDenied,
    Denied,
    ExecutionContext,
    can,
    execution_context,
    has_permission,
    member_holds,
)
from apps.audit.services import Entity, record
from apps.contacts.models import Contact
from apps.conversations import attention, media, outbound_media
from apps.conversations.channels import REASONS, Claim, Media, SendResult
from apps.conversations.limits import APART, fits, media_caps
from apps.conversations.models import (
    EDITS_MAX,
    HIST,
    META_ERROR,
    META_ID,
    NOT_FAILED,
    PHONE_ALERTS,
    PREVIEW_MAX,
    SOCIAL,
    AttentionMode,
    ChannelAccount,
    ContactIdentity,
    Conversation,
    ConversationAssignment,
    Credential,
    Delivery,
    Message,
    MessageType,
    Platform,
    Status,
)
from apps.conversations.policy import (
    HUMAN_AGENT_TAG,
    PURPOSES,
    ConversationClosed,
    require_allowed,
)
from apps.conversations.selectors import messaging_decision
from apps.conversations.text import clean_body as _body
from apps.files.models import File
from apps.organizations.selectors import lock_active_member
from core.db.constraints import violated
from core.observability.logging import get_logger
from core.outbox import emit
from core.sequences import allocate
from core.tenancy.context import TenantContext
from core.tenancy.scope import require_scope
from core.text import has_verify_mark

REOPEN_HOURS = 72  # D-INB-2: una RESOLVED recibe mensajes hasta 72 h después; luego se cierra
WINDOW_HOURS = 24  # la ventana de WhatsApp: un entrante con más de 24 h no reabre nada
KEY = "CONV"
ORDER = (Delivery.QUEUED, Delivery.SENDING, Delivery.SENT, Delivery.DELIVERED, Delivery.READ)
ZWJ, JOINERS = "\u200d", "\u200c\u200d"
LAST = ("last_message_at", "last_message_preview", "last_message_direction")
STAMPS = {
    "SENDING": "sending_at", "SENT": "sent_at", "DELIVERED": "delivered_at", "READ": "read_at",
    "FAILED": "failed_at",
}  # fmt: skip
EXTERNAL_MAX = 200
NAME_MAX = 100
# F7-13h: lo que el teléfono edita, el cuerpo de su medio sin pie de foto (como
# `outbound_media.LABELS`) y la frase de lo que eliminó allí.
PHONE_EDITABLE = (MessageType.TEXT, MessageType.IMAGE, MessageType.VIDEO)
PHONE_LABELS: dict[str, str] = {"IMAGE": "Imagen", "VIDEO": "Video"}
REVOKED = "Mensaje eliminado desde el teléfono"
logger = get_logger(__name__)
# MEDIA-07b: el `client_message_id` del pie que sale aparte, derivado del de su adjunto
CAPTION_NS = UUID("6f1c0e4e-7d0b-5a8e-9b9e-1459ca9710b0")
UNHELD = Q(held_for_id__isnull=True)  # lo que el reclamo y el barredor pueden despachar
SHIPPED = (Delivery.SENT, Delivery.DELIVERED, Delivery.READ)
EDITABLE = ("name", "display_identifier")  # la plataforma y el id externo no cambian


class AssignmentConflict(Exception):
    """Otra persona cambió la asignación (la versión ya no es la que leyó quien la pide) o la
    conversación ya tiene responsable (tomar) o ya no lo tiene (soltar)."""


class SandboxDisabled(Exception):
    """F1-14: el canal Sandbox está apagado en este entorno (`SANDBOX_INBOUND_ENABLED`)."""


class BadReference(ValueError):
    """Una referencia que no sirve (el contacto o la cuenta no son de la organización o están
    borrados). `field` dice cuál."""

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


class ClientMessageConflict(Exception):
    """Ese `client_message_id` ya es de otro mensaje (otro texto u otra conversación)."""


class UnverifiedContent(Exception):
    """El texto lleva la marca `[verificar]` del copiloto, también disfrazada (ADR-034 §9.3): un
    dato sin evidencia que nunca sale al cliente."""


class StaleVersion(Exception):
    """Otra petición cambió la cuenta después de la versión que se editaba."""


class TooLongForChannel(Exception):
    """El texto pasa del tope del canal de la conversación (`limits`, F7b-16): el canal nunca lo
    aceptaría."""


class MediaNotSupported(Exception):
    """El canal de la conversación no envía ese medio: su tipo o su tamaño no están en su tabla
    (`limits.media_caps`, F7b-16, MEDIA-07)."""


def _uuid(value: Any, what: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        raise ValueError(f"{what}: un identificador")
    try:
        return UUID(value)
    except ValueError:
        raise ValueError(f"{what}: un identificador") from None


def _preview(text: str) -> str:
    """Lo que la lista enseña del último mensaje: el comienzo, en una línea y sin caracteres de
    formato invisibles (se conservan ZWNJ y ZWJ, que el persa y los emoji necesitan). Si el corte
    cae dentro de una secuencia unida por ZWJ, se quita la secuencia entera en vez de partirla."""
    shown = "".join(c for c in text if unicodedata.category(c) != "Cf" or c in JOINERS)
    line = " ".join(shown.split())
    cut = line[:PREVIEW_MAX]
    while cut and (cut[-1] == ZWJ or line[len(cut) : len(cut) + 1] == ZWJ):  # dentro de una unión
        cut = cut[:-1]  # solo esa secuencia: los emoji anteriores se quedan
    return cut.rstrip()


def _external(value: Any) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= EXTERNAL_MAX:
        raise ValueError(f"id externo: un texto de 1 a {EXTERNAL_MAX} caracteres")
    if value != value.strip() or not value.isprintable():
        raise ValueError("id externo: sin espacios en los extremos ni caracteres de control")
    return value


def _sent(message: Message) -> dict[str, Any]:
    """Lo único que se audita de un mensaje: ids, dirección y longitud, nunca el texto."""
    return {
        "conversation_id": str(message.conversation_id),
        "direction": message.direction,
        "length": len(message.body),
    }


def _status(
    ctx: TenantContext, alias: str, convo: Conversation, new: str, action: str, **stamps: Any
) -> None:
    """Cambia el estado de la conversación (ya bloqueada), sube la versión y lo audita."""
    old = convo.status
    convo.status = new
    for field, value in stamps.items():
        setattr(convo, field, value)
    convo.version += 1
    convo.save(using=alias, update_fields=["status", *stamps, "version", "updated_at"])
    record(ctx, action, Entity("conversation", convo.pk, convo.number), {"status": [old, new]})
    if new in (Status.RESOLVED, Status.CLOSED):  # F8-08n: ya no espera a nadie
        attention.clear(ctx, alias, convo, "CLOSED")
    emit(  # una pista para la pantalla: solo ids
        ctx, "conversation.updated", aggregate_type="conversation", aggregate_id=convo.pk,
    )  # fmt: skip


def ensure_sandbox_account(ctx: TenantContext) -> ChannelAccount:
    """La cuenta Sandbox de la organización: la crea la primera vez (`channel_account.created`) y
    después la devuelve. Su id externo lleva el de la organización, así que es único en la
    plataforma. Con el canal apagado (production) no se crea ni se devuelve."""
    if not settings.SANDBOX_INBOUND_ENABLED:
        raise SandboxDisabled
    alias = require_scope(ctx)
    external = f"sandbox-{ctx.organization_id}"
    live = ChannelAccount.objects.using(alias).filter(
        platform=Platform.SANDBOX, external_account_id=external, deleted_at__isnull=True
    )
    with transaction.atomic(using=alias):
        found: ChannelAccount | None = live.first()
        if found is not None:
            return found
        try:
            with transaction.atomic(using=alias):
                made: ChannelAccount = ChannelAccount.objects.using(alias).create(
                    platform=Platform.SANDBOX,
                    name="Sandbox",
                    external_account_id=external,
                    created_by_user_id=ctx.user_id,
                )
        except IntegrityError as error:  # otra petición la creó a la vez
            if violated(error) != "channel_accounts_external_uq":
                raise
            again: ChannelAccount = live.get()
            return again
        record(ctx, "channel_account.created", Entity("channel_account", made.pk, made.name))
        return made


def update_channel_account(
    ctx: TenantContext, *, channel_account_id: UUID, version: int, **fields: Any
) -> ChannelAccount:
    """Cambia el nombre o el identificador visible de una cuenta si nadie la cambió desde
    `version`. **Ni la plataforma ni `external_account_id` cambian nunca** (el webhook resuelve la
    organización con ellos) ni el estado: este sigue a la conexión, y una cuenta no pasa a
    `CONNECTED` sin credencial verificada (Fase 7; la de Sandbox nace conectada). `ValueError`
    (también ante un campo no admitido); `StaleVersion`; `DoesNotExist`."""
    alias = require_scope(ctx)
    account_id = _uuid(channel_account_id, "cuenta")
    if type(version) is not int or not 1 <= version <= 2**31 - 1:
        raise ValueError("versión: un entero")
    if unknown := set(fields) - set(EDITABLE):
        raise ValueError(f"campos no admitidos: {sorted(unknown)}")
    for value in fields.values():
        if not isinstance(value, str) or len(value) > NAME_MAX or not value.isprintable():
            raise ValueError(f"texto de una línea de hasta {NAME_MAX} caracteres")
    if "name" in fields and not fields["name"].strip():
        raise ValueError("nombre: obligatorio")
    with transaction.atomic(using=alias):
        live = ChannelAccount.objects.using(alias).filter(deleted_at__isnull=True)
        account: ChannelAccount = live.select_for_update(no_key=True).get(pk=account_id)
        if account.version != version:
            raise StaleVersion
        changes = {
            k: [getattr(account, k), v] for k, v in fields.items() if getattr(account, k) != v
        }
        if changes:
            for field, (_, value) in changes.items():
                setattr(account, field, value)
            account.version += 1
            account.save(using=alias, update_fields=[*changes, "version", "updated_at"])
            record(ctx, "channel_account.updated", Entity("channel_account", account.pk), changes)
        return account


def _open(
    ctx: TenantContext, alias: str, contact_id: UUID, account_id: UUID,
    identity_id: UUID | None = None,
) -> tuple[Conversation, bool]:  # fmt: skip
    """La conversación no cerrada del contacto en la cuenta, o una nueva en cola (`PENDING`,
    D-INB-1). Con el contacto bloqueado. Una resuelta hace más de `REOPEN_HOURS` se cierra y se
    abre otra (D-INB-2)."""
    live = Contact.objects.using(alias).filter(pk=contact_id, deleted_at__isnull=True)
    if not live.select_for_update(no_key=True).values_list("pk", flat=True)[:1]:
        raise BadReference("contact_id")
    accounts = ChannelAccount.objects.using(alias).filter(pk=account_id, deleted_at__isnull=True)
    platform = accounts.values_list("platform", flat=True).first()
    if platform is None:
        raise BadReference("channel_account_id")
    if platform in SOCIAL and identity_id is None:  # no solo el disparador (ADR-035 §5)
        raise BadReference("contact_identity_id")
    open_ones = Conversation.objects.using(alias).exclude(status=Status.CLOSED)
    open_ones = open_ones.filter(contact_id=contact_id, channel_account_id=account_id)
    if (found := open_ones.select_for_update(no_key=True).first()) is not None:
        stale = dt.timedelta(hours=REOPEN_HOURS)
        if (
            found.status != Status.RESOLVED
            or timezone.now() - (found.resolved_at or found.updated_at) <= stale
        ):
            return found, False
        _status(ctx, alias, found, Status.CLOSED, "conversation.closed", closed_at=timezone.now())
    now = timezone.now()
    try:
        with transaction.atomic(using=alias):
            made: Conversation = Conversation.objects.using(alias).create(
                number=allocate(ctx, KEY, width=5, using=alias),
                contact_id=contact_id,
                channel_account_id=account_id,
                contact_identity_id=identity_id,
                last_message_at=now,
            )
    except IntegrityError as error:
        if violated(error) != "conversations_open_uq":
            raise
        return open_ones.get(), False  # otra petición la abrió entre medias
    meta = {"contact_id": str(contact_id), "channel_account_id": str(account_id)}
    record(ctx, "conversation.created", Entity("conversation", made.pk, made.number), None, meta)
    return made, True


def open_conversation(
    ctx: TenantContext,
    *,
    contact_id: UUID,
    channel_account_id: UUID,
    attention_mode: str = AttentionMode.HUMAN,
) -> tuple[Conversation, bool]:
    """Abre (o devuelve) la conversación del contacto en la cuenta; el segundo valor dice si se
    creó. Solo `HUMAN` hasta la Fase 8: los modos de IA existen en la base, pero ningún comando los
    pone. `BadReference("contact_id")` o `("channel_account_id")`; `ValueError`."""
    alias = require_scope(ctx)
    if attention_mode != AttentionMode.HUMAN:
        raise ValueError("modo de atención: solo HUMAN hasta la Fase 8 (IA)")
    contact_id, account_id = _uuid(contact_id, "contacto"), _uuid(channel_account_id, "cuenta")
    with transaction.atomic(using=alias):
        return _open(ctx, alias, contact_id, account_id)


def record_inbound(
    ctx: TenantContext,
    *,
    contact_id: UUID,
    channel_account_id: UUID,
    external_message_id: str,
    body: str,
    message_type: str = MessageType.TEXT,
    provider_at: dt.datetime | None = None,
    attachment: tuple[str, str] | None = None,
    contact_identity_id: UUID | None = None,
    standby: bool | None = None,
    social_media: tuple[str, str | None] | None = None,
) -> tuple[Message, bool]:
    """Registra un mensaje del cliente, idempotente por `(cuenta, external_message_id)`: repetirlo
    devuelve el mismo y no cambia nada. Abre o reutiliza la conversación (`PENDING` si es nueva),
    pone `last_inbound_at` y `last_message_at` y, según D-INB-2, pasa a `OPEN` una conversación en
    `WAITING_CUSTOMER` o `RESOLVED` dentro del plazo. Audita `message.received` y deja el evento
    `message.received` en el outbox (solo ids). `message_type` es `TEXT` o `UNSUPPORTED` (un
    marcador: el cuerpo es una frase fija del canal) o, con `attachment` (la clase y el id del
    medio, `media.found`), el tipo de ese medio (`media.TYPES`): su adjunto `PENDING` nace con el
    mensaje nuevo, en la misma transacción (un mensaje repetido no lo vuelve a crear).
    `provider_at` es el instante que informa el canal: ancla de la ventana de 24 h
    (`last_inbound_at`, acotado a «ahora» y sin retroceder); el orden del chat sigue siendo el de
    llegada. Con más de 24 h de antigüedad no reabre una conversación `WAITING_CUSTOMER` ni
    `RESOLVED` (se anota sin cambiarle el estado). En Instagram y Messenger, `contact_identity_id`
    (obligatoria) es la identidad del contacto en la cuenta: la del hilo nuevo (ADR-035 §5), y
    `standby` dice si otra app controla el hilo (ADR-035 §4): fija `standby_since` (`True`) o la
    limpia (`False`), solo si el mensaje es el entrante más reciente según el canal (en un empate
    la fija, nunca la limpia; sin `provider_at` cuenta la llegada); `None` (los demás canales) no
    la toca. `social_media` (MEDIA-04a, solo con `contact_identity_id`): la clase y la URL de la
    CDN (o `None`) del adjunto (`media.attach_url`); el tipo es `TEXT` o, MEDIA-04b, el de su
    clase (`media.TYPES`) con URL y `UNSUPPORTED` sin ella."""
    alias = require_scope(ctx)
    allowed: tuple[str, ...] = (MessageType.TEXT, MessageType.UNSUPPORTED)
    if attachment is not None:  # un medio: su tipo y nada más, con un id de solo dígitos
        kind, media_id = attachment
        ok = kind in media.TYPES and re.fullmatch(META_ID, str(media_id))
        allowed = (media.TYPES[kind],) if ok else ()
    if social_media is not None:
        if (
            contact_identity_id is None
            or attachment is not None
            or social_media[0] not in media.TYPES
        ):
            raise ValueError("el medio de Instagram o Messenger: solo de una identidad")
        # MEDIA-04b: con URL, el tipo de su clase; sin ella (`HOST_NOT_ALLOWED`), la etiqueta.
        shown = media.TYPES[social_media[0]] if social_media[1] is not None else "UNSUPPORTED"
        allowed = (MessageType.TEXT, shown)
    if message_type not in allowed:
        raise ValueError("tipo: TEXT o UNSUPPORTED, o el de su medio")
    contact_id, account_id = _uuid(contact_id, "contacto"), _uuid(channel_account_id, "cuenta")
    external, text = _external(external_message_id), _body(body)
    same = Message.objects.using(alias).filter(
        channel_account_id=account_id, external_message_id=external
    )
    with transaction.atomic(using=alias):
        if found := same.first():
            return found, False
        convo, _ = _open(ctx, alias, contact_id, account_id, contact_identity_id)
        now = timezone.now()
        seen = min(provider_at, now) if provider_at is not None else None
        stale = provider_at is not None and now - provider_at > dt.timedelta(hours=WINDOW_HOURS)
        try:
            with transaction.atomic(using=alias):
                message: Message = Message.objects.using(alias).create(
                    conversation_id=convo.pk, channel_account_id=account_id, direction="INBOUND",
                    sender_type="CONTACT", body=text, external_message_id=external,
                    message_type=message_type, provider_timestamp=seen,
                )  # fmt: skip
        except IntegrityError as error:
            if not external_conflict(error):
                raise
            return same.get(), False  # el mismo mensaje, a la vez
        if attachment is not None:
            media.attach(ctx, message, *attachment)
        if social_media is not None:
            media.attach_url(ctx, message, *social_media)
        at, before = seen or now, convo.last_inbound_at
        anchor = max(before, at) if before else at
        # Solo el entrante más reciente cambia el `standby`; en un empate (el canal da segundos)
        # lo fija, nunca lo limpia: ante la duda, nada responde solo (ADR-035 §4).
        if standby is not None and (before is None or at > before or (standby and at == before)):
            convo.standby_since = (convo.standby_since or anchor) if standby else None
        convo.last_inbound_at, convo.last_message_at = anchor, now
        convo.last_message_preview, convo.last_message_direction = _preview(text), "INBOUND"
        if convo.status in (Status.WAITING_CUSTOMER, Status.RESOLVED) and not stale:
            _status(  # con las marcas del mensaje: `update_fields` no las guardaría de otro modo
                ctx, alias, convo, Status.OPEN, "conversation.reopened", resolved_at=None,
                last_inbound_at=anchor, last_message_at=now, standby_since=convo.standby_since,
                last_message_preview=convo.last_message_preview, last_message_direction="INBOUND",
            )  # fmt: skip
        else:
            convo.save(
                using=alias, update_fields=[*LAST, "last_inbound_at", "standby_since", "updated_at"]
            )
        record(ctx, "message.received", Entity("message", message.pk), None, _sent(message))
        ids = {
            "conversation_id": convo.pk,
            "channel_account_id": account_id,
            "contact_id": contact_id,
        }
        emit(  # para quien se suscriba (la IA, las automatizaciones): solo ids, nunca el texto
            ctx, "message.received", aggregate_type="message", aggregate_id=message.pk,
            payload={key: str(value) for key, value in ids.items()},
        )  # fmt: skip
        return message, True


def external_conflict(error: IntegrityError) -> bool:
    """¿Es el choque con `messages_external_uq` (el id del proveedor ya está en otro mensaje de la
    cuenta)? Por el nombre de la restricción que da PostgreSQL, nunca por el texto del error."""
    return violated(error) == "messages_external_uq"


def record_echo(
    ctx: TenantContext, *, contact_id: UUID, channel_account_id: UUID, external_message_id: str,
    body: str, message_type: str, provider_at: dt.datetime | None, alert: str | None,
    attachment: tuple[str, str] | None = None,
) -> tuple[Message, bool]:  # fmt: skip
    """Un eco de la app del teléfono (ADR-032 §4, F7-13g), idempotente por `external_message_id`:
    saliente `SENT` de `BUSINESS_APP` (sin vendedor, D-COEX-04) y `PHONE_APP`. Sin política, sin
    ventana (`last_inbound_at` no cambia), sin `message.received` (ni IA ni aviso). `PENDING` u
    `OPEN` pasan a `WAITING_CUSTOMER` sin tocar la asignación. `alert`: bloqueado o de baja. F7-13h:
    `attachment` (imagen o video) nace `PENDING`; un eco `UNSUPPORTED` o anterior al último del
    cliente no toca la conversación (no acaba «Sin responder»)."""
    alias = require_scope(ctx)
    allowed: tuple[str, ...] = (MessageType.TEXT, MessageType.UNSUPPORTED)
    if attachment is not None:  # solo imagen o video, con un id de solo dígitos
        ok = attachment[0] in PHONE_LABELS and re.fullmatch(META_ID, str(attachment[1]))
        allowed = (attachment[0],) if ok else ()
    if message_type not in allowed:
        raise ValueError("tipo: TEXT o UNSUPPORTED, o el de su medio")
    if alert is not None and alert not in PHONE_ALERTS:
        raise ValueError("aviso: " + ", ".join(PHONE_ALERTS))
    contact_id, account_id = _uuid(contact_id, "contacto"), _uuid(channel_account_id, "cuenta")
    external, text = _external(external_message_id), _body(body)
    same = Message.objects.using(alias).filter(
        channel_account_id=account_id, external_message_id=external
    )
    with transaction.atomic(using=alias):
        if found := same.first():
            return found, False
        convo, _ = _open(ctx, alias, contact_id, account_id)
        now = timezone.now()
        at = min(provider_at, now) if provider_at is not None else now
        try:
            with transaction.atomic(using=alias):
                message: Message = Message.objects.using(alias).create(
                    conversation_id=convo.pk, channel_account_id=account_id, direction="OUTBOUND",
                    sender_type="BUSINESS_APP", origin="PHONE_APP", body=text,
                    external_message_id=external, message_type=message_type,
                    provider_timestamp=at, delivery_status="SENT", sent_at=at, phone_alert=alert,
                )  # fmt: skip
        except IntegrityError as error:
            if not external_conflict(error):
                raise
            return same.get(), False  # el mismo id, a la vez
        if attachment is not None:
            media.attach(ctx, message, *attachment)
        late = convo.last_inbound_at is not None and at < convo.last_inbound_at
        last = {"last_message_at": now, "last_message_preview": _preview(text)}
        last["last_message_direction"] = "OUTBOUND"
        if late or message_type == MessageType.UNSUPPORTED:  # la métrica: la cuenta y el motivo
            reason = "LATE" if late else "UNSUPPORTED"
            logger.info("meta.webhook.echo_not_reply", channel_account_id=str(account_id),
                        reason=reason)  # fmt: skip
        elif convo.status in (Status.PENDING, Status.OPEN):
            _status(ctx, alias, convo, Status.WAITING_CUSTOMER, "conversation.waiting", **last)
        else:
            for field, value in last.items():
                setattr(convo, field, value)
            convo.save(using=alias, update_fields=[*LAST, "updated_at"])
        record(
            ctx, "message.echoed", Entity("message", message.pk), None,
            _sent(message) | ({"alert": alert} if alert else {}),
        )  # fmt: skip
        emit(  # solo para la pantalla (`realtime`): ids, nunca el texto
            ctx, "message.updated", aggregate_type="message", aggregate_id=message.pk,
            payload={"conversation_id": str(convo.pk)},
        )  # fmt: skip
        return message, True


def change_echo(
    ctx: TenantContext, *, channel_account_id: UUID, external_message_id: str, change_id: str,
    action: str, text: str | None, provider_at: dt.datetime | None,
) -> str | None:  # fmt: skip
    """Un `edit` o `revoke` del teléfono (ADR-032 §4, F7-13h) sobre el mensaje de **esa** cuenta
    con ese id: `None` si quedó (o ya estaba), o el motivo para ignorarlo. El cuerpo sustituido
    queda en `edits` (la base exige ese rastro); eliminar pone una frase fija y nunca borra la fila
    ni su adjunto. `text`: el texto o pie de foto nuevo."""
    alias = require_scope(ctx)
    if action not in ("edit", "revoke"):
        raise ValueError("acción: edit o revoke")
    account_id = _uuid(channel_account_id, "cuenta")
    target, change = _external(external_message_id), _external(change_id)
    mine = Message.objects.using(alias).filter(
        channel_account_id=account_id, external_message_id=target
    )
    with transaction.atomic(using=alias):
        if (convo_id := mine.values_list("conversation_id", flat=True).first()) is None:
            return "UNKNOWN_MESSAGE"
        convo = _locked(alias, convo_id)  # el orden de siempre: conversación, luego mensaje
        found = mine.select_for_update().get()
        history = list(found.edits or [])
        if found.origin != "PHONE_APP":
            return "NOT_PHONE_APP"
        if found.revoked_at is not None:
            return None if action == "revoke" else "REVOKED"
        if any(entry.get("id") == change for entry in history):
            return None  # el mismo cambio otra vez
        now = timezone.now()
        at = min(provider_at, now) if provider_at is not None else now
        new = REVOKED
        if action == "edit":
            if found.message_type not in PHONE_EDITABLE:
                return "NOT_EDITABLE"
            if len(history) >= EDITS_MAX - 1:  # la última plaza es para la eliminación
                return "EDIT_LIMIT"
            if found.edited_at is not None and at < found.edited_at:
                return "STALE_EDIT"
            if (shown := _body(text) if text else PHONE_LABELS.get(found.message_type)) is None:
                return "UNREADABLE"
            new = shown
        old, stamp = found.body, "edited_at" if action == "edit" else "revoked_at"
        entry = {"id": change, "action": action, "at": at.isoformat(), "body": old}
        found.edits = [*history, entry]
        found.body = new
        setattr(found, stamp, at)
        found.save(using=alias, update_fields=["body", "edits", stamp])
        # Lo eliminado nunca queda en la lista; lo editado, si nada posterior la cambió.
        quiet = Q(message_type=MessageType.UNSUPPORTED)
        if convo.last_inbound_at is not None:
            quiet |= Q(provider_timestamp__lt=convo.last_inbound_at)
        later = Message.objects.using(alias).filter(
            conversation_id=convo.pk, created_at__gt=found.created_at
        ).exclude(direction="INTERNAL").exclude(Q(origin="PHONE_APP") & quiet)  # fmt: skip
        listed = convo.last_message_preview == _preview(old)
        if listed and (action == "revoke" or not later.exists()):
            convo.last_message_preview = _preview(new)
            convo.save(using=alias, update_fields=["last_message_preview", "updated_at"])
            emit(ctx, "conversation.updated", aggregate_type="conversation", aggregate_id=convo.pk)
        verb = "edited" if action == "edit" else "revoked"
        record(ctx, f"message.{verb}", Entity("message", found.pk), None, _sent(found))
        emit(  # solo para la pantalla: ids, nunca el texto
            ctx, "message.updated", aggregate_type="message", aggregate_id=found.pk,
            payload={"conversation_id": str(convo.pk)},
        )  # fmt: skip
        return None


class Said(NamedTuple):
    """Un mensaje del historial ya leído (F7-13j): `delivery`, solo si lo envió el negocio."""

    external: str
    at: dt.datetime
    inbound: bool
    body: str
    message_type: str
    delivery: str | None


def _history_id(at: dt.datetime, n: int) -> UUID:
    """Un UUIDv7 con la hora del mensaje (y su puesto en el hilo): el chat, que ordena por id, lo
    pone en su sitio aunque llegue en otro trozo, antes o después."""
    ms, rand = int(at.timestamp()) * 1000 + min(n, 999), secrets.randbits(74)
    return UUID(int=ms << 80 | 7 << 76 | (rand >> 62) << 64 | 2 << 62 | rand & (2**62 - 1))


def record_history(
    ctx: TenantContext, *, contact_id: UUID, channel_account_id: UUID, said: list[Said]
) -> int:
    """Un hilo del historial (ADR-032 §8, F7-13j): mensajes `HISTORY` en la conversación del
    historial del contacto en la cuenta, `CLOSED` (nunca la viva), sin asignación ni ventana; el id
    en su espacio (`HIST`): lo vivo con ese id se registra igual. Lo ya importado o vivo no se
    repite. Sin auditoría por mensaje ni eventos. Devuelve cuántos escribió."""
    alias = require_scope(ctx)
    contact_id, account_id = _uuid(contact_id, "contacto"), _uuid(channel_account_id, "cuenta")
    now = timezone.now()
    rows = {s.external: s._replace(at=min(s.at, now)) for s in said if _external(HIST + s.external)}
    mine = Message.objects.using(alias).filter(channel_account_id=account_id)
    ids = [*rows, *(HIST + k for k in rows)]  # lo llegado en vivo, o ya importado
    seen = mine.filter(external_message_id__in=ids).values_list("external_message_id", flat=True)
    known = {k.removeprefix(HIST) for k in seen}
    fresh = sorted((s for k, s in rows.items() if k not in known), key=lambda s: s.at)
    if not fresh:
        return 0
    last = fresh[-1]
    with transaction.atomic(using=alias):
        found = (
            mine.filter(origin="HISTORY", conversation__contact_id=contact_id)
            .values_list("conversation_id", flat=True)
            .first()
        )
        if found is None:
            convo: Conversation = Conversation.objects.using(alias).create(
                number=allocate(ctx, KEY, width=5, using=alias), contact_id=contact_id,
                channel_account_id=account_id, status=Status.CLOSED, closed_at=last.at,
                last_message_at=last.at, last_message_preview=_preview(last.body),
                last_message_direction="INBOUND" if last.inbound else "OUTBOUND",
            )  # fmt: skip
        else:
            convo = _locked(alias, found)
            if last.at > convo.last_message_at:
                convo.last_message_at, convo.last_message_preview = last.at, _preview(last.body)
                convo.last_message_direction = "INBOUND" if last.inbound else "OUTBOUND"
                convo.save(using=alias, update_fields=[*LAST, "updated_at"])
        Message.objects.using(alias).bulk_create(
            [_history_message(ctx, convo, n, s) for n, s in enumerate(fresh)],
            batch_size=500, ignore_conflicts=True,
        )  # fmt: skip
    return len(fresh)


def _history_message(ctx: TenantContext, convo: Conversation, n: int, said: Said) -> Message:
    out = {} if said.inbound else {"delivery_status": said.delivery, "sent_at": said.at}
    if said.delivery == "FAILED":
        out |= {"failed_at": said.at, "provider_error_code": "PROVIDER_REJECTED"}
    return Message(
        id=_history_id(said.at, n), organization_id=ctx.organization_id, conversation_id=convo.pk,
        channel_account_id=convo.channel_account_id, origin="HISTORY",
        direction="INBOUND" if said.inbound else "OUTBOUND",
        sender_type="CONTACT" if said.inbound else "BUSINESS_APP", body=_body(said.body),
        external_message_id=HIST + said.external, message_type=said.message_type,
        provider_timestamp=said.at, **out,
    )  # fmt: skip


def _insert(
    ctx: TenantContext, alias: str, convo: Conversation, client_id: UUID | None, text: str,
    **fields: Any,
) -> tuple[Message, bool]:  # fmt: skip
    """Guarda un mensaje del actor en la conversación bloqueada; con `client_id` repetido y el mismo
    texto en la misma conversación devuelve el que ya estaba. `ClientMessageConflict` si no."""
    if client_id is not None:
        same = Message.objects.using(alias).filter(client_message_id=client_id)
        if (found := same.first()) is not None:
            if (found.conversation_id, found.direction, found.body, found.message_type) != (
                convo.pk, fields["direction"], text, fields.get("message_type", MessageType.TEXT),
            ):  # fmt: skip
                raise ClientMessageConflict
            return found, False
    sender = {"sender_type": "USER", "sender_user_id": ctx.user_id}
    try:
        with transaction.atomic(using=alias):
            made: Message = Message.objects.using(alias).create(
                conversation_id=convo.pk, channel_account_id=convo.channel_account_id,
                body=text, client_message_id=client_id, **sender, **fields,
            )  # fmt: skip
    except IntegrityError as error:
        if violated(error) != "messages_client_uq":
            raise
        raise ClientMessageConflict from None  # el mismo id en otra conversación, a la vez
    return made, True


def _locked(alias: str, conversation_id: UUID) -> Conversation:
    found: Conversation = (
        Conversation.objects.using(alias).select_for_update(no_key=True).get(pk=conversation_id)
    )
    return found


def _allowed(ctx: TenantContext, code: str) -> ExecutionContext:
    """El actor es un miembro activo y tiene el permiso: **antes** de leer la conversación, así que
    quien no lo tiene no distingue una conversación que existe de una que no."""
    ectx = execution_context(ctx)  # `AccessDenied` si no es un miembro activo
    if not has_permission(ectx, code):
        raise AccessDenied(Denied.PERMISSION)
    return ectx


def _in_scope(ectx: ExecutionContext, code: str, convo: Conversation) -> None:
    """La conversación (la bloqueada) está en el alcance del actor; si no, el mismo `DoesNotExist`,
    con el mismo texto, que una desconocida."""
    if not can(ectx, code, convo):
        raise Conversation.DoesNotExist("Conversation matching query does not exist.")


def record_outbound(
    ctx: TenantContext, *, conversation_id: UUID, client_message_id: UUID, body: str,
    purpose: str, media: outbound_media.Prepared | None = None,
) -> tuple[Message, bool]:  # fmt: skip
    """Pone en cola (`QUEUED`) un mensaje del actor al cliente, idempotente por
    `client_message_id` (el mismo id con otro texto es `ClientMessageConflict`, nunca una
    sobrescritura). Siempre nace `QUEUED`: ningún argumento elige otro estado. Cuenta como
    actividad y, si la conversación estaba en cola (`PENDING`), la pasa a `OPEN` (D-INB-1). Audita
    `message.queued` y deja el evento `message.queued` en el outbox (ids, sin texto).
    `ConversationClosed` si está cerrada, `ChannelUnavailable` si el canal no está conectado,
    `ContactBlocked` si el contacto está bloqueado y `WindowClosed` si pasó la ventana del canal
    (`policy.evaluate`, que se guarda en el mensaje; un reenvío de lo ya guardado sí se devuelve);
    `ClientMessageConflict`; `DoesNotExist` (también fuera del alcance de `messages.send`);
    `AccessDenied` sin el permiso. `purpose` (`policy.PURPOSES`; sin valor por omisión: quien llama
    dice para qué escribe): un seguimiento (`FOLLOW_UP`) a quien se dio de baja es `ConsentRevoked`,
    la respuesta (`CUSTOMER_REPLY`) no. `UnverifiedContent` si el texto (o el pie de foto) lleva la
    marca `[verificar]` (F8-08a). Plantillas: F7-10. Con `media` (F7-09b, el blob limpio ya
    guardado por `outbound_media.prepare`) el mensaje es de su tipo y crea su archivo `CLEAN`; un
    reintento es el mismo solo con el mismo archivo (`sha256`) y el mismo pie. `TooLongForChannel`
    o `MediaNotSupported` si el canal no lo aceptaría (`limits`, F7b-16, MEDIA-07), sin crear nada.
    MEDIA-07b: en Instagram y Messenger (`limits.APART`) el adjunto lleva su etiqueta y el pie va en
    un segundo texto, creado aquí retenido (`held_for_id`, sin evento) hasta que
    `settle_outbound` vea el adjunto aceptado."""
    alias = require_scope(ctx)
    if purpose not in PURPOSES:
        raise ValueError("propósito no admitido")
    if media is not None:
        outbound_media.check(ctx, media)
    conversation_id, client_id = (
        _uuid(conversation_id, "conversación"),
        _uuid(client_message_id, "id"),
    )
    text = _body(body)
    if has_verify_mark(text):  # lo mismo que se guarda y se envía; antes de la transacción
        raise UnverifiedContent
    if media is not None and outbound_media.units(text) > outbound_media.CAPTION_MAX:  # WhatsApp
        raise ValueError(f"pie de foto: hasta {outbound_media.CAPTION_MAX} unidades UTF-16")
    with transaction.atomic(using=alias):
        ectx = _allowed(ctx, "messages.send")
        convo = _locked(alias, conversation_id)
        _in_scope(ectx, "messages.send", convo)
        earlier = Message.objects.using(alias).filter(client_message_id=client_id).first()
        snapshot = None
        if earlier is None:  # un reenvío de lo ya guardado se devuelve aunque ya no se pueda enviar
            decision = messaging_decision(convo, alias=alias, purpose=purpose, sender="USER")
            require_allowed(decision)  # cerrada, sin canal, bloqueado, ventana cerrada o baja
            _channel_takes(alias, convo, text, media)  # F7b-16: también el tope del pie aparte
            snapshot = decision.as_json()
        elif media and not File.objects.using(alias).filter(
            pk=earlier.file_id, sha256=media.sha256
        ).exists():  # fmt: skip
            raise ClientMessageConflict  # el mismo id con otro archivo
        typed = {"message_type": media.kind, "file_id": media.file_id} if media else {}
        caption, shown = None, text
        if media and text != outbound_media.LABELS[media.kind] and _platform(alias, convo) in APART:
            caption, text = text, outbound_media.LABELS[media.kind]  # el adjunto, sin pie
        if media and earlier is None:
            File.objects.using(alias).create(
                id=media.file_id, storage_key=media.key, original_name=media.name,
                mime_type=media.mime, size_bytes=media.size, sha256=media.sha256,
                purpose=outbound_media.PURPOSE, created_by_user_id=ctx.user_id,
                scan_status="CLEAN", scan_checked_at=timezone.now(),  # `prepare` lo escaneó
            )  # fmt: skip
        message, created = _insert(
            ctx, alias, convo, client_id, text, direction="OUTBOUND", delivery_status="QUEUED",
            policy_decision=snapshot, **typed,
        )  # fmt: skip
        if media and not created:  # un reintento: el mismo pie aparte, o ninguno
            derived = uuid5(CAPTION_NS, str(client_id))
            apart = Message.objects.using(alias).filter(
                client_message_id=derived, conversation_id=convo.pk
            )
            if apart.values_list("body", flat=True).first() != caption:
                raise ClientMessageConflict
        if created and caption is not None:
            _hold(ctx, alias, convo, message, caption)
        if created:
            now = timezone.now()
            if convo.status == Status.PENDING:  # con la marca: `update_fields` no la guardaría sola
                _status(
                    ctx, alias, convo, Status.OPEN, "conversation.opened", last_message_at=now,
                    last_message_preview=_preview(shown), last_message_direction="OUTBOUND",
                )  # fmt: skip
            else:
                convo.last_message_at = now
                convo.last_message_preview, convo.last_message_direction = (
                    _preview(shown),
                    "OUTBOUND",
                )
                convo.save(using=alias, update_fields=[*LAST, "updated_at"])
            record(ctx, "message.queued", Entity("message", message.pk), None, _sent(message))
            # F8-08n: el aviso de traspaso no atiende; F8-08l2: sin solicitud no se lee el texto
            if attention.waiting(convo) and not attention.handoff_reply(ctx, shown):
                attention.clear(ctx, alias, convo, "REPLIED", message_id=message.pk)
            ids = {"conversation_id": convo.pk, "channel_account_id": convo.channel_account_id}
            emit(  # para el despachador (F6-04b); solo ids, nunca el texto
                ctx,
                "message.queued",
                aggregate_type="message",
                aggregate_id=message.pk,
                payload={key: str(value) for key, value in ids.items()},
            )
        return message, created


def _platform(alias: str, convo: Conversation) -> str:
    """La plataforma de la cuenta de la conversación (ya bloqueada y en el alcance)."""
    found = ChannelAccount.objects.using(alias).filter(pk=convo.channel_account_id)
    return found.values_list("platform", flat=True).first() or ""


def _channel_takes(
    alias: str, convo: Conversation, text: str, media: outbound_media.Prepared | None
) -> None:
    """`MediaNotSupported` o `TooLongForChannel` (el texto, o el pie de un medio) antes de crear
    nada (F7b-16, MEDIA-07)."""
    platform = _platform(alias, convo)
    caps = media_caps(platform)
    if media is not None and not 0 < media.size <= caps.get(media.kind, 0):
        raise MediaNotSupported
    if not fits(platform, text):
        raise TooLongForChannel


def _hold(
    ctx: TenantContext, alias: str, convo: Conversation, attached: Message, caption: str
) -> None:
    """MEDIA-07b: el pie del adjunto recién creado, como un texto retenido (`held_for_id`) con la
    misma decisión de la política y sin evento: ni el reclamo ni el barredor lo despachan (y
    `not_before`, pasado el plazo del barredor, para la imagen anterior). Su id deriva del del
    adjunto; si ya existía, `ClientMessageConflict` y nada queda."""
    wait = dt.timedelta(minutes=settings.INBOX_GIVE_UP_AFTER_MINUTES + 1)
    held, created = _insert(
        ctx, alias, convo, uuid5(CAPTION_NS, str(attached.client_message_id)), caption,
        direction="OUTBOUND", delivery_status="QUEUED", policy_decision=attached.policy_decision,
        held_for_id=attached.pk, not_before=timezone.now() + wait,
    )  # fmt: skip
    if not created:
        raise ClientMessageConflict
    record(ctx, "message.queued", Entity("message", held.pk), None, _sent(held))


def replayed_media(
    ctx: TenantContext, *, conversation_id: UUID, client_message_id: UUID, caption: str | None,
    sha256: str,
) -> Message | None:  # fmt: skip
    """El medio que el actor ya guardó en esta conversación con ese `client_message_id`, el mismo
    pie (en él o aparte, MEDIA-07b) y el mismo archivo (`sha256`), o `None` (UX-INBOX-04c). Un
    reintento idéntico se devuelve antes de la política, como en `record_outbound`, y sin volver a
    escanear ni guardar el archivo.
    Solo bloquea si ya coincide todo, también el cuerpo (la vista es una transacción: el bloqueo no
    debe cubrir el antivirus), y lo vuelve a leer bajo el bloqueo, tras el permiso y el alcance de
    `messages.send`. Cualquier diferencia es `None`: decide el camino de siempre y sus errores."""
    alias = require_scope(ctx)
    conversation_id, client_id = (
        _uuid(conversation_id, "conversación"),
        _uuid(client_message_id, "id"),
    )
    pairs = (Q(message_type=k, body=v) for k, v in outbound_media.LABELS.items())  # sin pie
    label = Q(*pairs, _connector=Q.OR)
    apart = Message.objects.using(alias).filter(  # MEDIA-07b: el pie que salió aparte
        conversation_id=conversation_id, client_message_id=uuid5(CAPTION_NS, str(client_id))
    )
    if caption:
        body = Q(body=caption) | label & Q(Exists(apart.filter(body=caption)))
    else:
        body = label & ~Q(Exists(apart))
    mine = Message.objects.using(alias).filter(
        body, conversation_id=conversation_id, client_message_id=client_id, direction="OUTBOUND",
        sender_type="USER", sender_user_id=ctx.user_id, message_type__in=outbound_media.LABELS,
        file_id__in=File.objects.using(alias).filter(sha256=sha256).values("pk"),
    )  # fmt: skip
    if not mine.exists():  # sin bloqueo: lo nuevo pasa por `record_outbound`
        return None
    with transaction.atomic(using=alias):
        ectx = _allowed(ctx, "messages.send")
        convo = _locked(alias, conversation_id)
        _in_scope(ectx, "messages.send", convo)
        found: Message | None = mine.first()  # otra vez, bajo el bloqueo
        return found


def queue_confirmation(ctx: TenantContext, *, conversation_id: UUID, body: str) -> Message | None:
    """Pone en cola un texto fijo del sistema al cliente (F7-08b: la confirmación de una baja o un
    alta), sin persona (`SYSTEM`) ni permiso: lo llama el canal en la transacción del mensaje
    entrante. Es una respuesta (`CUSTOMER_REPLY`): si la política la niega, no escribe nada y
    devuelve `None`."""
    alias = require_scope(ctx)
    text = _body(body)
    with transaction.atomic(using=alias):
        convo = _locked(alias, _uuid(conversation_id, "conversación"))
        decision = messaging_decision(convo, alias=alias)
        if not decision.allowed:
            return None
        message: Message = Message.objects.using(alias).create(
            conversation_id=convo.pk, channel_account_id=convo.channel_account_id, body=text,
            direction="OUTBOUND", sender_type="SYSTEM", delivery_status="QUEUED",
            policy_decision=decision.as_json(),
        )  # fmt: skip
        convo.last_message_at = timezone.now()
        convo.last_message_preview, convo.last_message_direction = _preview(text), "OUTBOUND"
        convo.save(using=alias, update_fields=[*LAST, "updated_at"])
        record(ctx, "message.queued", Entity("message", message.pk), None, _sent(message))
        ids = {"conversation_id": convo.pk, "channel_account_id": convo.channel_account_id}
        emit(  # para el despachador, como `record_outbound`; solo ids
            ctx, "message.queued", aggregate_type="message", aggregate_id=message.pk,
            payload={key: str(value) for key, value in ids.items()},
        )  # fmt: skip
        return message


def add_note(
    ctx: TenantContext, *, conversation_id: UUID, body: str, client_message_id: UUID | None = None
) -> tuple[Message, bool]:
    """Una nota interna: nunca sale por un canal (`INTERNAL` y `NOTE`, por `CHECK`), no cuenta como
    mensaje de la conversación y se admite también en una cerrada. Idempotente si trae
    `client_message_id`. Exige `messages.note` y su alcance, como `record_outbound`. Audita
    `message.noted`."""
    alias = require_scope(ctx)
    conversation_id = _uuid(conversation_id, "conversación")
    client_id = None if client_message_id is None else _uuid(client_message_id, "id")
    text = _body(body)
    with transaction.atomic(using=alias):
        ectx = _allowed(ctx, "messages.note")
        convo = _locked(alias, conversation_id)
        _in_scope(ectx, "messages.note", convo)
        note, created = _insert(
            ctx, alias, convo, client_id, text, direction="INTERNAL", message_type="NOTE"
        )
        if created:
            record(ctx, "message.noted", Entity("message", note.pk), None, _sent(note))
        return note, created


def _advances(old: str | None, new: str, unknown: bool = False) -> bool:
    """¿Es `new` un paso adelante de `old`? Saltar pasos vale; `FAILED` solo desde antes de
    entregar y no se abandona, salvo un `FAILED` con `PROVIDER_UNKNOWN` (`unknown`), que un estado
    tardío de entrega reconcilia. Lo mismo que el disparador de la base."""
    if old == Delivery.FAILED and unknown:
        return new in (Delivery.SENT, Delivery.DELIVERED, Delivery.READ)
    if old is None or old == Delivery.FAILED or new == old:
        return False
    if new == Delivery.FAILED:
        return old in (Delivery.QUEUED, Delivery.SENDING, Delivery.SENT)
    return ORDER.index(Delivery(new)) > ORDER.index(Delivery(old))


def advance_delivery(
    ctx: TenantContext,
    *,
    message_id: UUID,
    status: str,
    at: dt.datetime | None = None,
    reason: str | None = None,
    detail: str | None = None,
) -> Message:
    """Hace avanzar el estado de entrega de un mensaje saliente y fija su marca de tiempo (`at`, o
    ahora). Un estado que no es un paso adelante (repetido, tardío o tras `FAILED`) se ignora: ni
    error ni cambio ni auditoría. Un `FAILED` con un motivo definitivo sobre un `FAILED` con
    `PROVIDER_UNKNOWN` corrige el motivo, el detalle y `failed_at` una sola vez (F7b-15). Audita
    `message.delivery_changed`, con el `reason` (un motivo corto de `channels.REASONS`, solo con
    `FAILED`) en los metadatos. `detail` (F7b-13, solo con
    `FAILED`): el código numérico del proveedor, que se guarda y no se audita. `ValueError` si el
    estado no existe, el motivo o el detalle no valen o el mensaje no es saliente;
    `DoesNotExist`."""
    alias = require_scope(ctx)
    message_id = _uuid(message_id, "mensaje")
    if not isinstance(status, str) or status not in Delivery.values:
        raise ValueError("estado de entrega: uno de " + ", ".join(Delivery.values))
    if at is not None and (not isinstance(at, dt.datetime) or at.utcoffset() is None):
        raise ValueError("fecha: con zona horaria")
    if reason is not None and (status != Delivery.FAILED or reason not in REASONS):
        raise ValueError("motivo: uno de " + ", ".join(REASONS) + ", solo con FAILED")
    if detail is not None and (status != Delivery.FAILED or not re.fullmatch(META_ERROR, detail)):
        raise ValueError("detalle: el código numérico del proveedor, solo con FAILED")
    with transaction.atomic(using=alias):
        found = Message.objects.using(alias).select_for_update(no_key=True)
        message: Message = found.get(pk=message_id)
        if message.direction != "OUTBOUND":
            raise ValueError("solo lo saliente tiene estado de entrega")
        late = message.provider_error_code == "PROVIDER_UNKNOWN"
        # F7b-15: un `FAILED` definitivo corrige, una vez, el «no se sabe» del plazo (el estado no
        # cambia; lo guarda también el disparador `messages_failure_settled`)
        settles = late and message.delivery_status == status == Delivery.FAILED
        settles = settles and reason not in (None, "PROVIDER_UNKNOWN")
        if not (settles or _advances(message.delivery_status, status, late)):
            return message
        old, stamp = message.delivery_status, STAMPS[status]
        # Condicional: el disparador de la base lanza `check_violation` ante un estado atrasado, y
        # eso abortaría la transacción de quien llama. Con el bloqueo no debería pasar nunca; el
        # `WHERE` lo hace imposible aunque alguien quite el bloqueo.
        # `sending_at` (el reclamo) lo reescribe la base con su reloj (F7b-21, `0064`)
        fields = {stamp: at or timezone.now(), "provider_error_code": reason}
        fields["provider_error_detail"] = detail
        if late and not settles:
            fields["failed_at"] = None  # no falló: salió (lo reconcilia un estado tardío)
        moved = (
            Message.objects.using(alias)
            .filter(
                pk=message.pk, delivery_status=old, provider_error_code=message.provider_error_code
            )
            .update(delivery_status=status, **fields)
        )
        message.refresh_from_db(using=alias)
        if moved:
            changes = {"delivery_status": [old, status]}
            why = None if reason is None else {"reason": reason}
            why = {"reconciled": "PROVIDER_UNKNOWN"} if late else why
            if settles:  # solo cambió el motivo
                changes = {"provider_error_code": ["PROVIDER_UNKNOWN", str(reason)]}
                why = {"reason": str(reason), "corrected": "PROVIDER_UNKNOWN"}
            record(ctx, "message.delivery_changed", Entity("message", message.pk), changes, why)
            emit(  # una pista para la pantalla: solo ids
                ctx, "message.updated", aggregate_type="message", aggregate_id=message.pk,
                payload={"conversation_id": str(message.conversation_id)},
            )  # fmt: skip
        failed = message.delivery_status == Delivery.FAILED
        if moved and failed and message.provider_error_code != "PROVIDER_UNKNOWN":
            _fail_held(ctx, alias, message)  # antes de bloquear la conversación
            _reply_failed(ctx, alias, message)  # también un `PROVIDER_UNKNOWN` que se corrige
        return message


def _fail_held(ctx: TenantContext, alias: str, attached: Message) -> None:
    """MEDIA-07b: el adjunto falló con un motivo definitivo: su pie retenido falla con el mismo
    motivo, sin el número de Meta. Bloqueos: adjunto → pie → conversación; `SKIP LOCKED`, porque
    quien llama puede tener ya la conversación (el reclamo) y el único otro que bloquea un pie
    retenido es el barredor, que también lo cierra."""
    held = Message.objects.using(alias).filter(
        held_for_id=attached.pk, delivery_status=Delivery.QUEUED
    )
    for pk in held.select_for_update(no_key=True, skip_locked=True).values_list("pk", flat=True):
        reason = attached.provider_error_code
        advance_delivery(ctx, message_id=pk, status=Delivery.FAILED, reason=reason)


def _release(ctx: TenantContext, alias: str, attached: UUID) -> None:
    """MEDIA-07b: Meta aceptó el adjunto (el resultado del adaptador): su pie retenido vuelve a la
    cola de siempre, una vez, con su evento `message.queued` (solo ids). Su propio reclamo vuelve a
    mirar la política."""
    held = Message.objects.using(alias).filter(
        held_for_id=attached, delivery_status=Delivery.QUEUED
    )
    for message in held.select_for_update(no_key=True):
        Message.objects.using(alias).filter(pk=message.pk).update(held_for_id=None, not_before=None)
        ids = {
            "conversation_id": message.conversation_id,
            "channel_account_id": message.channel_account_id,
        }
        emit(
            ctx, "message.queued", aggregate_type="message", aggregate_id=message.pk,
            payload={key: str(value) for key, value in ids.items()},
        )  # fmt: skip


def _reply_failed(ctx: TenantContext, alias: str, message: Message) -> None:
    """F7b-14: un saliente terminó `FAILED` (no `PROVIDER_UNKNOWN`: pudo salir). Con la
    conversación bloqueada después del mensaje (nadie bloquea una conversación y luego espera a un
    mensaje ya escrito: el reclamo los salta), vuelve a mirar «Sin responder»: lo último es
    nuestro, el cliente escribió y ninguna respuesta desde su último mensaje pudo llegar. Y la
    solicitud de persona que esa respuesta atendía se reabre si nada la sustituye. Quitar la marca
    con un mensaje nuevo lo hace la base (`conversations_reply_guard`, migración 0061)."""
    convo = _locked(alias, message.conversation_id)
    mine = Message.objects.using(alias).filter(conversation_id=convo.pk)
    since = mine.filter(direction="INBOUND").aggregate(at=Max("created_at"))["at"]
    failed = (
        convo.last_message_direction == "OUTBOUND"
        and since is not None
        and not mine.filter(NOT_FAILED, direction="OUTBOUND", created_at__gt=since).exists()
    )
    if failed != convo.last_reply_failed:  # la pantalla ya relee con `message.updated`
        Conversation.objects.using(alias).filter(pk=convo.pk).update(
            last_reply_failed=failed, updated_at=timezone.now()
        )
    attention.reply_failed(ctx, alias, convo, message.pk)


def _fail_from(
    ctx: TenantContext, message_id: UUID, reason: str, was: str, detail: str | None = None
) -> Message | None:
    alias = require_scope(ctx)
    message_id = _uuid(message_id, "mensaje")
    with transaction.atomic(using=alias):
        locked = Message.objects.using(alias).select_for_update(no_key=True)
        if not locked.filter(pk=message_id, delivery_status=was).exists():
            return None  # ya salió, ya se cerró o no existe: no se toca
        return advance_delivery(
            ctx, message_id=message_id, status=Delivery.FAILED, reason=reason, detail=detail
        )


def fail_queued(
    ctx: TenantContext, *, message_id: UUID, reason: str, detail: str | None = None
) -> Message | None:
    """Deja `FAILED` un mensaje que sigue `QUEUED` (los reintentos del despachador se agotaron),
    con `detail`, el código de Meta del último límite (F7b-17), si lo hubo."""
    return _fail_from(ctx, message_id, reason, "QUEUED", detail)


def fail_sending(ctx: TenantContext, *, message_id: UUID, reason: str) -> Message | None:
    """Deja `FAILED` un mensaje que sigue `SENDING` (el barredor: venció el plazo sin saber si
    salió, `PROVIDER_UNKNOWN`). Uno que ya se cerró, o que no existe, no se toca."""
    return _fail_from(ctx, message_id, reason, "SENDING")


def _assign(
    ctx: TenantContext, alias: str, convo: Conversation, user_id: UUID | None, reason: str,
    expected: int | None, *, only_free: bool = False,
) -> Conversation:  # fmt: skip
    """Cambia el responsable de la conversación (ya bloqueada): el único punto que escribe la
    asignación (ADR-007). El `UPDATE` es condicional a la versión que se leyó (y, al tomar, a que
    siga sin responsable), así que dos a la vez no pisan: una gana, la otra `AssignmentConflict`.
    Deja la fila inmutable de `conversation_assignments`, la auditoría y el evento, solo con ids.
    Soltar una `OPEN` la devuelve a la cola (`PENDING`, D-INB-1)."""
    if convo.status == Status.CLOSED:
        raise ConversationClosed
    if (expected is not None and expected != convo.assignment_version) or (
        only_free and convo.assigned_user_id is not None
    ):
        raise AssignmentConflict
    old, now = convo.assigned_user_id, timezone.now()
    status = Status.PENDING if user_id is None and convo.status == Status.OPEN else convo.status
    same = Conversation.objects.using(alias).filter(
        pk=convo.pk, assignment_version=convo.assignment_version
    )
    moved = (same.filter(assigned_user_id__isnull=True) if only_free else same).update(
        assigned_user_id=user_id, assigned_at=None if user_id is None else now, status=status,
        assignment_version=F("assignment_version") + 1, version=F("version") + 1, updated_at=now,
    )  # fmt: skip
    if not moved:
        raise AssignmentConflict
    if user_id is not None:  # F8-08n: una persona la atiende; soltarla no lo es
        attention.clear(ctx, alias, convo, "ASSIGNED")
    ConversationAssignment.objects.using(alias).create(
        conversation_id=convo.pk, previous_team_id=convo.assigned_team_id, previous_user_id=old,
        new_team_id=convo.assigned_team_id, new_user_id=user_id, reason_code=reason,
        assigned_by_user_id=ctx.user_id,
    )  # fmt: skip
    changes = {"assigned_user_id": [str(old) if old else None, str(user_id) if user_id else None]}
    if status != convo.status:
        changes["status"] = [convo.status, status]
    record(ctx, "conversation.assigned", Entity("conversation", convo.pk, convo.number), changes,
           {"reason": reason})  # fmt: skip
    ids = {"previous_user_id": old, "user_id": user_id}
    emit(
        ctx, "conversation.assigned", aggregate_type="conversation", aggregate_id=convo.pk,
        payload={key: str(value) if value else None for key, value in ids.items()},
    )  # fmt: skip
    convo.refresh_from_db(using=alias)
    return convo


def _assigner(
    ctx: TenantContext, alias: str, conversation_id: UUID, *, recheck: bool = True
) -> Conversation:
    """El actor tiene `conversations.assign` y ve la conversación (`conversations.view` y su
    alcance); si no la ve, el mismo `DoesNotExist` que una desconocida. La devuelve bloqueada.
    Se mira antes de bloquear (lo que la persona veía) y, con `recheck`, otra vez con la fila
    bloqueada: transferir o soltar lo que otra persona acaba de llevarse de su alcance sería
    saltarse el alcance. Al tomar no hace falta: si alguien se la llevó, el conflicto lo dice (y
    quien nunca la vio ya recibió el 404 de antes)."""
    conversation_id = _uuid(conversation_id, "conversación")
    ectx = _allowed(ctx, "conversations.assign")
    seen = Conversation.objects.using(alias).filter(pk=conversation_id).first()
    if seen is None:
        raise Conversation.DoesNotExist("Conversation matching query does not exist.")
    _in_scope(ectx, "conversations.view", seen)
    convo = _locked(alias, conversation_id)
    if recheck:
        _in_scope(ectx, "conversations.view", convo)
    return convo


def _version(value: Any) -> int | None:
    if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 1):
        raise ValueError("versión: un entero desde 1")
    return value


def take_conversation(
    ctx: TenantContext, *, conversation_id: UUID, expected_version: int | None = None
) -> Conversation:
    """El actor toma una conversación que nadie tiene (`TAKE`). `AssignmentConflict` si otra
    persona la tomó antes o cambió la versión; `ConversationClosed`; `DoesNotExist`;
    `AccessDenied` sin `conversations.assign`."""
    alias, expected = require_scope(ctx), _version(expected_version)
    with transaction.atomic(using=alias):
        convo = _assigner(ctx, alias, conversation_id, recheck=False)
        assert ctx.user_id is not None  # noqa: S101 — `_allowed` ya exigió un miembro
        return _assign(ctx, alias, convo, ctx.user_id, "TAKE", expected, only_free=True)


def transfer_conversation(
    ctx: TenantContext, *, conversation_id: UUID, user_id: UUID, expected_version: int | None = None
) -> Conversation:
    """Pasa la conversación a otra persona (`TRANSFER`; `MANUAL` si no tenía responsable). Quien
    recibe es miembro activo con `conversations.view`: si no, `BadReference("user_id")`, con el
    mismo error para todo caso (no se revela quién existe). Ya la tiene: `AssignmentConflict`."""
    alias, expected = require_scope(ctx), _version(expected_version)
    target = _uuid(user_id, "persona")
    with transaction.atomic(using=alias):
        convo = _assigner(ctx, alias, conversation_id)
        if not (
            lock_active_member(target)
            and member_holds(execution_context(ctx), target, "conversations.view")
        ):
            raise BadReference("user_id")
        if convo.assigned_user_id == target:
            raise AssignmentConflict
        reason = "TRANSFER" if convo.assigned_user_id else "MANUAL"
        return _assign(ctx, alias, convo, target, reason, expected)


def release_conversation(
    ctx: TenantContext, *, conversation_id: UUID, expected_version: int | None = None
) -> Conversation:
    """Deja la conversación sin responsable (`MANUAL`); el equipo, si lo hay, la conserva.
    `AssignmentConflict` si ya no tiene responsable."""
    alias, expected = require_scope(ctx), _version(expected_version)
    with transaction.atomic(using=alias):
        convo = _assigner(ctx, alias, conversation_id)
        if convo.assigned_user_id is None:
            raise AssignmentConflict
        return _assign(ctx, alias, convo, None, "MANUAL", expected)


def claim_outbound(ctx: TenantContext, *, message_id: UUID) -> Claim | None:
    """Reclama un mensaje saliente `QUEUED` (F7-05b): `QUEUED` → `SENDING` y devuelve lo que el
    adaptador necesita. Con la conversación bloqueada y la cuenta con `FOR SHARE` (desconectarla
    espera; dos envíos de una cuenta no se serializan) re-evalúa la política justo antes de enviar:
    si ya no se puede, queda `FAILED` con el motivo y devuelve `None`. Idempotente: lo que no está
    `QUEUED`, ajeno, inexistente, aún dentro de su espera (`not_before`: un evento reentregado no
    envía antes) o que otro despachador reclama a la vez da `None`."""
    alias = require_scope(ctx)
    message_id = _uuid(message_id, "mensaje")
    with transaction.atomic(using=alias):
        waiting = Q(not_before__isnull=True) | Q(not_before__lte=timezone.now())  # tras su espera
        queued = Message.objects.using(alias).filter(  # un pie retenido, nunca (MEDIA-07b)
            waiting, UNHELD, pk=message_id, direction="OUTBOUND", delivery_status="QUEUED"
        )
        row = queued.values(
            "conversation_id", "channel_account_id", "conversation__contact_id"
        ).first()
        if row is None:
            return None
        # Orden de bloqueos: cuenta → contacto → conversación (como `ingress.seen`, `receive` y
        # `_open`): sin ciclos, y un STOP en registro y este reclamo se serializan.
        with connections[alias].cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM channel_accounts WHERE id = %s FOR SHARE",
                [row["channel_account_id"]],
            )
            cursor.execute(
                "SELECT 1 FROM contacts WHERE id = %s FOR SHARE", [row["conversation__contact_id"]]
            )
        convo = _locked(alias, row["conversation_id"])  # el mismo orden que `record_outbound`
        message = queued.select_for_update(no_key=True, skip_locked=True).first()
        if message is None:  # otro despachador lo reclama, o ya salió
            return None
        account = ChannelAccount.objects.using(alias).get(pk=convo.channel_account_id)
        # el de encolar; sin él (un mensaje anterior a F7-08b), el más estricto
        purpose = (message.policy_decision or {}).get("purpose") or "FOLLOW_UP"
        decision = messaging_decision(
            convo, account=account, alias=alias, purpose=purpose, sender=message.sender_type
        )
        queued.update(policy_decision=decision.as_json())  # la última decisión queda en el mensaje
        if decision.reason is not None:
            advance_delivery(
                ctx, message_id=message.pk, status=Delivery.FAILED, reason=decision.reason
            )
            return None
        shown = None
        if message.file_id is not None:  # D-F7-04: solo sale lo que el antivirus dio por limpio
            file = File.objects.using(alias).get(pk=message.file_id)
            kind = outbound_media.TYPES.get(file.mime_type)
            if file.purpose != outbound_media.PURPOSE or kind != message.message_type:
                advance_delivery(  # un archivo que no se preparó para salir (p. ej., uno entrante)
                    ctx, message_id=message.pk, status=Delivery.FAILED, reason="ADAPTER_REJECTED"
                )
                return None
            if file.scan_status != "CLEAN":
                advance_delivery(
                    ctx, message_id=message.pk, status=Delivery.FAILED, reason="MEDIA_NOT_SCANNED"
                )
                return None
            label = outbound_media.LABELS[message.message_type]
            shown = Media(
                message.message_type, file.storage_key, file.mime_type, file.sha256,
                file.original_name, None if message.body == label else message.body,
            )  # fmt: skip
        live = Credential.objects.using(alias).filter(
            pk=account.credential_id, owner_id=account.pk, revoked_at__isnull=True
        )  # viva y de esta cuenta
        token = message.echo_token
        if account.platform in SOCIAL and token is None:  # ADR-035 §6: el eco la devuelve
            token = secrets.token_hex(16)
            queued.update(echo_token=token)
        advance_delivery(ctx, message_id=message.pk, status=Delivery.SENDING)
        return Claim(
            message_id=message.pk, account_id=account.pk, platform=account.platform,
            phone_number_id=account.external_account_id, body=message.body,
            recipient=_recipient(alias, convo, account),
            credential=live.first() if account.credential_id else None, media=shown,
            parent_id=account.external_parent_id,
            human_agent=decision.mode == HUMAN_AGENT_TAG, echo_token=token,
            coexistence=account.connection_mode == "COEXISTENCE",
        )  # fmt: skip


def _recipient(alias: str, convo: Conversation, account: ChannelAccount) -> str:
    """El destinatario en el canal (ADR-035 §6): en Messenger e Instagram, el id de la identidad de
    la conversación **en esa misma cuenta**; si no, el teléfono del contacto. Vacío si no lo hay
    (el adaptador lo rechaza sin llamar al canal)."""
    if account.platform in SOCIAL:
        found = ContactIdentity.objects.using(alias).filter(
            pk=convo.contact_identity_id, channel_account_id=account.pk
        )
        return found.values_list("external_id", flat=True).first() or ""
    phone = Contact.objects.using(alias).filter(pk=convo.contact_id)
    return phone.values_list("primary_phone_e164", flat=True).first() or ""


def release_outbound(ctx: TenantContext, *, message_id: UUID, wait: dt.timedelta) -> int | None:
    """Devuelve a la cola un `SENDING` que seguro no salió (nunca tras un resultado ambiguo), cuenta
    el intento y no lo deja reintentar antes de `wait` (`not_before`: el barredor de la cola no lo
    reencola antes). Emite `message.updated` (F7b-17). Devuelve los intentos, o `None` si ya no
    estaba `SENDING`."""
    alias = require_scope(ctx)
    message_id = _uuid(message_id, "mensaje")
    with transaction.atomic(using=alias):
        held = Message.objects.using(alias).filter(pk=message_id, delivery_status="SENDING")
        if not held.select_for_update(no_key=True).exists():
            return None
        held.update(
            delivery_status=Delivery.QUEUED, sending_at=None, not_before=timezone.now() + wait,
            dispatch_attempts=F("dispatch_attempts") + 1,
        )  # fmt: skip
        changes = {"delivery_status": [Delivery.SENDING, Delivery.QUEUED]}
        record(ctx, "message.delivery_changed", Entity("message", message_id), changes, None)
        message: Message = Message.objects.using(alias).get(pk=message_id)
        emit(  # F7b-17: la burbuja deja «Enviando» mientras espera el reintento; solo ids
            ctx, "message.updated", aggregate_type="message", aggregate_id=message_id,
            payload={"conversation_id": str(message.conversation_id)},
        )  # fmt: skip
        attempts: int = message.dispatch_attempts
        return attempts


def settle_outbound(ctx: TenantContext, *, message_id: UUID, result: SendResult) -> Message | None:
    """Cierra un `SENDING` con la respuesta del adaptador: `SENT` (y `DELIVERED` si el canal lo
    entregó) o `FAILED` con un motivo de `channels.REASONS` (uno raro: `ADAPTER_REJECTED`). Un
    rechazo que llega cuando el plazo ya lo cerró con `PROVIDER_UNKNOWN` lo corrige por la misma
    rama de F7b-15, una vez (F7b-18); con cualquier otro estado, `None` y nada cambia. Si un eco
    del teléfono ya tiene ese id, sale `SENT` sin él y sin error (F7-13d17, #1406)."""
    alias = require_scope(ctx)
    message_id = _uuid(message_id, "mensaje")
    with transaction.atomic(using=alias):
        mine = Message.objects.using(alias).filter(pk=message_id)
        held = mine.filter(delivery_status="SENDING")
        if not held.select_for_update(no_key=True).exists():
            unsure = mine.filter(
                delivery_status=Delivery.FAILED, provider_error_code="PROVIDER_UNKNOWN"
            )
            if (
                result.ok
                and mine.filter(delivery_status__in=SHIPPED).select_for_update(no_key=True).exists()
            ):  # MEDIA-07b: su eco llegó antes que la respuesta del adaptador
                _release(ctx, alias, message_id)
            if result.ok or not unsure.select_for_update(no_key=True).exists():
                return None  # una aceptación tardía la reconcilia el webhook, no esto
        if not result.ok:
            reason = result.reason if result.reason in REASONS else "ADAPTER_REJECTED"
            return advance_delivery(
                ctx, message_id=message_id, status=Delivery.FAILED, reason=reason,
                detail=result.detail,
            )  # fmt: skip
        try:  # en un punto de guardado: el choque no estropea la transacción del cierre
            with transaction.atomic(using=alias):
                held.update(external_message_id=result.external_id)
        except IntegrityError as error:
            if not external_conflict(error):
                raise
            # F7-13d17 (#1406): el eco del teléfono ya guardó ese id (dejó de esperar a la carrera,
            # o su `to` no era el teléfono del contacto). Sale `SENT` sin él: el id y los estados
            # siguen en el eco, una sola vez. El registro, solo con el id del mensaje.
            logger.warning("inbox.settle_echo_conflict", message_id=str(message_id))
        sent = advance_delivery(ctx, message_id=message_id, status=Delivery.SENT)
        _release(ctx, alias, message_id)  # MEDIA-07b: en la misma transacción que el `SENT`
        if result.delivered:
            return advance_delivery(ctx, message_id=message_id, status=Delivery.DELIVERED)
        return sent
