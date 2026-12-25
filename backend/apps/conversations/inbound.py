"""Mensajes entrantes de WhatsApp (F7-04; ADR-029 §5): del ítem enrutado por el procesador
(`ingress.route`, con el scope de la organización de la cuenta registrada) al contacto, la
conversación y el mensaje del Inbox, con los comandos de F6 (`record_inbound`).

Todo lo que viene de Meta es dato no confiable. El texto se sanea **antes** de los comandos, que
rechazan en vez de limpiar. El teléfono se normaliza a E.164 y el contacto se busca y se crea bajo
`pg_advisory_xact_lock` de (organización, teléfono), sin índice único (los contactos admiten
homónimos, ADR-028): el segundo proceso espera, encuentra el del primero y lo reutiliza. Nunca se
fusiona. El nombre del perfil no se usa para buscar. Nada de aquí registra un teléfono ni un texto.

Un texto (ya saneado) que es exactamente una palabra de baja o de alta de la organización
(`contacts.keywords`, F7-08b) revoca lo proactivo del canal de la cuenta (`policy.CONSENT_CHANNELS`)
o levanta una baja de palabra, con el mensaje como evidencia, y si cambió algo encola una
confirmación fija con el nombre del canal: en la transacción del mensaje y solo la primera vez que
llega. Vale igual en Instagram y Messenger (F7b-05b, ADR-035 §5); en `standby` la baja queda, pero
no se responde. Una imagen, un audio, un video, un sticker o un documento (MEDIA-03; solo se
mira su id, nunca su nombre ni su pie) con un id válido
(`media.found`) es un mensaje de su tipo (F7-09a2b; el sticker, `IMAGE`) con la frase fija como
cuerpo, y su adjunto nace con él en `record_inbound` (un webhook repetido no lo vuelve a crear); sin
id válido sigue siendo `UNSUPPORTED`.

Instagram y Messenger (F7b-04b, ADR-035 §5): sin teléfono. El cliente es su identidad en la cuenta
(PSID o IGSID): la primera vez nace un contacto con un nombre fijo y su `contact_identities`, bajo
`pg_advisory_xact_lock` de (cuenta, id) y con `ON CONFLICT DO NOTHING` y relectura; **nunca** se
fusiona con otro contacto (D-F7b-05). El texto se sanea igual; un adjunto, una mención o un mensaje
no soportado es `UNSUPPORTED` con una frase fija; la respuesta a una historia lleva la suya.
MEDIA-04b: una imagen, un audio, un video o un archivo que se baja (`media.found_social`, con URL
válida) es un mensaje del tipo de su clase con su frase fija, como en WhatsApp. Los
ecos, los leídos y las entregas esperan a F7b-05; reacciones, borrados y lo demás se cuentan.

El contacto nuevo de Instagram emite `contact_identity.created`: su nombre llega después
(`profiles`, F7b-04c, D-F7b-06).
"""

import datetime as dt
import unicodedata
from typing import Any

from django.conf import settings
from django.db import connections
from django.db.models import QuerySet
from django.utils import timezone

from apps.contacts import keywords
from apps.contacts.commands import create_contact
from apps.contacts.consents import keyword_stop, lift_keyword_stop
from apps.contacts.models import Contact
from apps.contacts.selectors import is_revoked
from apps.conversations import commands, ingest_alerts, media, policy
from apps.conversations.models import (
    BODY_MAX,
    HIST,
    ChannelAccount,
    ContactIdentity,
    Conversation,
    Message,
    MessageType,
)
from apps.conversations.profiles import SOCIAL_NAMES
from core.observability.logging import get_logger
from core.outbox import emit
from core.tenancy.context import TenantContext
from core.tenancy.scope import require_scope
from core.text import shows_all, unhide

logger = get_logger(__name__)
ZWJ = "‍"
KEEP = frozenset({"\n", "\t", "‌", ZWJ, "‎", "‏", "؜"})  # y las marcas LRM, RLM, ALM
NAME_MAX = 100
LABELS = {  # lo que ve el chat de lo que aún no se entiende: una frase fija, nunca el contenido
    "image": "Imagen recibida", "audio": "Audio recibido", "video": "Video recibido",
    "document": "Documento recibido", "sticker": "Sticker recibido",
    "location": "Ubicación recibida", "contacts": "Contacto recibido",
    "interactive": "Respuesta interactiva recibida", "button": "Respuesta interactiva recibida",
}  # fmt: skip
GENERIC = "Mensaje no soportado"
PHONE_DOCUMENT = "Documento enviado desde el teléfono"  # hasta que haya antivirus (D-F7-04)
SOCIAL_LABELS = {  # `attachments[].type` de Instagram y Messenger [S7] [S18]
    "image": "Imagen recibida", "audio": "Audio recibido", "video": "Video recibido",
    "file": "Archivo recibido", "share": "Publicación compartida",
    "ig_post": "Publicación compartida", "ig_reel": "Reel compartido",
    "story_mention": "Te mencionó en una historia", "fallback": "Enlace compartido",
}  # fmt: skip
STORY_REPLY = "Respondió a tu historia"
CONFIRMATIONS = {  # D-F7-05: texto fijo en español (a confirmar por el propietario), por canal
    platform: {
        keywords.OPT_OUT: f"Listo: ya no te enviaremos mensajes por iniciativa nuestra por {name}. "
        "Si nos escribes, te seguiremos respondiendo.",
        keywords.OPT_IN: f"Listo: volverás a recibir nuestros mensajes por {name}.",
    }
    for platform, name in (
        ("WHATSAPP", "WhatsApp"), ("MESSENGER", "Messenger"), ("INSTAGRAM", "Instagram")
    )
}  # fmt: skip


class Deferred(Exception):  # noqa: N818 — un eco que espera (`reason`: el motivo de la ingesta)
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Throttled(Exception):  # noqa: N818 — el tope de contactos nuevos por minuto
    """Se alcanzó el tope de contactos nuevos de la cuenta: el ítem se reintenta, no se pierde."""


def _cut(text: str, limit: int) -> str:
    """Hasta `limit` caracteres sin partir una secuencia unida por ZWJ (un emoji de familia)."""
    cut = text[:limit]
    while cut and (cut[-1] == ZWJ or text[len(cut) : len(cut) + 1] == ZWJ):
        cut = cut[:-1]
    return cut


def tag(char: str) -> bool:
    """El bloque Tags entero (U+E0000–E007F), también sus puntos sin asignar (categoría `Cn`)."""
    return 0xE0000 <= ord(char) <= 0xE007F


def clean_text(raw: str) -> str:
    """El texto de un cliente listo para `record_inbound`: sin controles (salvo el salto de línea y
    el tabulador), sin caracteres de formato invisibles ni controles de dirección (se conservan
    ZWNJ, ZWJ, LRM, RLM y ALM), sin Tags U+E0000–E007F (un canal de inyección de instrucciones
    para la IA), sin sustitutos ni `\\u0000`, con `\\n` por `\\r\\n`, recortado a `BODY_MAX`
    y sin lo que no se ve fuera de su sitio (`core.text.unhide`, F8-11: selectores sin base,
    marcas en cadena, uniones sueltas). Nunca lanza: lo que se guarda es lo que leerá la IA."""
    return unhide(_scrub(raw))


def _scrub(raw: str) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    kept = [
        c for c in text
        if c in KEEP or (unicodedata.category(c) not in ("Cc", "Cf", "Cs") and not tag(c))
    ]  # fmt: skip
    return _cut("".join(kept), BODY_MAX)


def visible(text: str) -> bool:
    return any(unicodedata.category(c) not in ("Cc", "Cf", "Zs", "Zl", "Zp") for c in text)


def profile_name(raw: Any) -> str:
    """El nombre del perfil, saneado, en una línea y de hasta 100 caracteres (o vacío). Sin
    `unhide`: un nombre con datos ocultos lo rechaza después `core.text.name` (F2-131)."""
    if not isinstance(raw, str):
        return ""
    return _cut(" ".join(_scrub(raw).split()), NAME_MAX).strip()


def normalize_phone(wa_id: Any) -> str | None:
    """El `wa_id` de Meta (el teléfono sin `+`) en E.164, o `None` si no lo es. Con las rarezas de
    dos países (a confirmar con Meta): México envía un `1` tras el `52` y Argentina un `9` tras el
    `54`; se quitan para que las dos formas del mismo número sean un solo contacto."""
    if not isinstance(wa_id, str) or not wa_id.isascii() or not wa_id.isdigit():
        return None
    digits = wa_id
    if len(digits) == 13 and digits.startswith(("521", "549")):
        digits = digits[:2] + digits[3:]
    phone = f"+{digits}"
    return phone if 8 <= len(digits) <= 15 and digits[0] != "0" else None


def variants(phone: str) -> list[str]:
    """Las formas con las que un contacto puede tener ya ese número (las de México y Argentina)."""
    forms = [phone]
    if len(phone) == 13 and phone.startswith(("+52", "+54")):
        forms.append(phone[:3] + ("1" if phone.startswith("+52") else "9") + phone[3:])
    return forms


def instant(raw: Any) -> dt.datetime | None:
    """El `timestamp` de Meta (segundos Unix en texto) como instante; `None` si no es creíble."""
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdigit():
        return None
    seconds = int(raw)
    if not 1_000_000_000 <= seconds <= 4_102_444_800:  # de 2001 a 2100
        return None
    return dt.datetime.fromtimestamp(seconds, dt.UTC)


def _find(alias: str, account_id: Any, phones: list[str]) -> Contact | None:
    """El contacto de ese teléfono: el de conversación abierta en esta cuenta o el más antiguo."""
    found = list(
        Contact.objects.using(alias)
        .filter(primary_phone_e164__in=phones, deleted_at__isnull=True)
        .order_by("created_at", "id")
    )
    if len(found) > 1:
        talking = (
            Conversation.objects.using(alias)
            .filter(channel_account_id=account_id, contact_id__in=[c.pk for c in found])
            .exclude(status="CLOSED")
            .order_by("-last_message_at")
            .values_list("contact_id", flat=True)
            .first()
        )
        found.sort(key=lambda c: c.pk != talking)  # estable: si no hay, el más antiguo
    return found[0] if found else None


def _lock(alias: str, key: str) -> None:
    """Bloqueo de aviso hasta que acabe la transacción del scope (el segundo espera al primero)."""
    with connections[alias].cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [key])


def _capped(alias: str, account_id: Any) -> bool:
    """¿Ya nacieron en el último minuto tantos contactos nuevos por esta cuenta como permite el
    tope? Cuenta los contactos de un mensaje entrante cuya primera conversación es de la cuenta."""
    since = timezone.now() - dt.timedelta(minutes=1)
    threads = Conversation.objects.using(alias).filter(
        channel_account_id=account_id, created_at__gte=since
    )
    born = Contact.objects.using(alias).filter(
        source=Contact.Source.INBOUND_MESSAGE, created_at__gte=since,
        pk__in=threads.values("contact_id"),
    )  # fmt: skip
    return born.count() >= settings.INBOUND_NEW_CONTACTS_PER_MINUTE


def _contact(
    ctx: TenantContext, alias: str, account: ChannelAccount, phone: str, name: str
) -> Contact:
    """El contacto de ese teléfono o uno nuevo (con el bloqueo del teléfono ya tomado)."""
    if (contact := _find(alias, account.pk, variants(phone))) is not None:
        return contact
    _lock(alias, f"wa-cap:{account.pk}")  # contar y crear, uno a uno: orden teléfono, cuenta
    if _capped(alias, account.pk):
        raise Throttled
    try:
        return create_contact(
            ctx, display_name=name or phone, primary_phone_e164=phone,
            source=Contact.Source.INBOUND_MESSAGE,
        )  # fmt: skip
    except ValueError:  # un nombre que el comando no acepta: el teléfono es el nombre
        return create_contact(
            ctx, display_name=phone, primary_phone_e164=phone,
            source=Contact.Source.INBOUND_MESSAGE,
        )  # fmt: skip


def receive(ctx: TenantContext, account: ChannelAccount, message: dict[str, Any]) -> str | None:
    """Registra un mensaje entrante de la cuenta. Devuelve `None` si quedó registrado (o ya lo
    estaba), o el motivo por el que se ignora: `REACTION`, `NO_PHONE` (sin `from`: solo el BSUID) o
    `BAD_PHONE` (un `from` mal formado). `Throttled` si hay que crear un contacto y la cuenta
    alcanzó el tope por minuto: el procesador reintenta."""
    alias = require_scope(ctx)
    kind, external = message.get("type"), message["id"]
    if kind == "reaction":  # se ignoran, con un contador (sin quién ni a qué mensaje)
        logger.info("meta.webhook.reaction_ignored")
        return "REACTION"
    if message.get("from") in (None, ""):  # solo el BSUID (F7-14): se cuenta, sin quién ni qué
        logger.info(
            "meta.webhook.no_phone", channel_account_id=str(account.pk),
            type=kind if kind == "text" or kind in LABELS else "other",
            user_id_seen=message.get("user_id_seen") is True,
        )  # fmt: skip
        return "NO_PHONE"
    if (phone := normalize_phone(message.get("from"))) is None:
        return "BAD_PHONE"
    body, message_type, attachment = None, MessageType.UNSUPPORTED, media.found(kind, message)
    if kind == "text":
        body = clean_text(message["text"]["body"])
    if body is not None and visible(body) and shows_all(body):  # si no, un texto fijo
        message_type = MessageType.TEXT
    else:
        body = LABELS.get(str(kind), GENERIC) if kind != "text" else GENERIC
        if attachment is not None:
            message_type = MessageType(media.TYPES[attachment[0]])
    _lock(alias, f"wa:{ctx.organization_id}:{phone}")
    contact = _contact(ctx, alias, account, phone, profile_name(message.get("profile_name")))
    at = instant(message.get("timestamp"))
    saved, created = commands.record_inbound(
        ctx, contact_id=contact.pk, channel_account_id=account.pk, external_message_id=external,
        body=body, message_type=message_type, provider_at=at, attachment=attachment,
    )  # fmt: skip
    if created:
        ingest_alerts.provider_time(at)  # el desfase de nuestro reloj (F7b-05g): solo cifras
    if created and message_type == MessageType.TEXT:
        _keyword(ctx, contact.pk, saved, account.platform, saved.body, at)
    return None


def _when(echo: dict[str, Any]) -> dt.datetime | None:
    stamp = echo.get("timestamp")  # texto en los ejemplos de Meta, entero en sus tablas
    return instant(str(stamp) if isinstance(stamp, int) and not isinstance(stamp, bool) else stamp)


def _said(found: Any) -> str | None:
    """El texto o el pie de foto de un eco (o de lo que trae un `edit`), si se puede mostrar."""
    kind = found.get("type") if isinstance(found, dict) else None
    inner = found.get(kind) if isinstance(kind, str) else None
    raw = inner.get("body" if kind == "text" else "caption") if isinstance(inner, dict) else None
    text = clean_text(raw) if isinstance(raw, str) else ""
    return text if visible(text) and shows_all(text) else None


def _change(
    ctx: TenantContext, account: ChannelAccount, echo: dict[str, Any], kind: str, *, race: bool
) -> str | None:
    """`edit` o `revoke` del teléfono (F7-13h), solo en esta cuenta; sin su mensaje, espera."""
    change: dict[str, Any] = found if isinstance(found := echo.get(kind), dict) else {}
    target = change.get("original_message_id")
    if not isinstance(target, str) or target.startswith(HIST):  # nunca lo importado
        reason: str | None = "BAD_CHANGE"
    else:
        new = _said(change.get("message")) if kind == "edit" else None
        reason = commands.change_echo(
            ctx, channel_account_id=account.pk, external_message_id=target, change_id=echo["id"],
            action=kind, text=new, provider_at=_when(echo),
        )  # fmt: skip
    if reason == "UNKNOWN_MESSAGE" and race:
        raise Deferred("MESSAGE_NOT_FOUND")
    if reason is not None:  # la métrica: la cuenta, la acción y el motivo
        logger.info("meta.webhook.echo_change_ignored", channel_account_id=str(account.pk),
                    action=kind, reason=reason)  # fmt: skip
    return reason


def receive_echo(
    ctx: TenantContext, account: ChannelAccount, echo: dict[str, Any], *, race: bool
) -> str | None:
    """Un eco de la app del teléfono ya enrutado (ADR-032 §4): `None` si quedó registrado (o ya
    estaba) o el motivo para ignorarlo. `Deferred` si espera: sin teléfono (#1344) o, con `race`,
    un envío del CRM a ese teléfono en esta cuenta que sigue `SENDING`. Medios: F7-13h."""
    alias = require_scope(ctx)
    kind, external, to = echo.get("type"), echo["id"], echo.get("to")
    if kind in ("edit", "revoke"):
        return _change(ctx, account, echo, kind, race=race)
    if to in (None, ""):  # se cuenta, sin quién ni qué; el ítem no se pierde
        logger.info("meta.webhook.echo_no_phone", channel_account_id=str(account.pk))
        raise Deferred("NO_PROCESSOR")
    if (phone := normalize_phone(to)) is None:
        return "BAD_PHONE"
    said = _said(echo)
    found = media.found(kind, echo) if kind in ("image", "video") else None
    body, message_type = (said, MessageType.TEXT) if kind == "text" and said else (
        GENERIC, MessageType.UNSUPPORTED)  # fmt: skip
    if found is not None:
        body, message_type = said or commands.PHONE_LABELS[found[0]], MessageType(found[0])
    elif kind == "document":
        body = PHONE_DOCUMENT
    mine = Message.objects.using(alias).filter(channel_account_id=account.pk)
    if mine.filter(external_message_id=external).exists():
        return None  # repetido, o el eco de un envío del propio CRM: nada que escribir
    _lock(alias, f"wa:{ctx.organization_id}:{phone}")
    phones = variants(phone)
    sending = mine.filter(
        direction="OUTBOUND", delivery_status="SENDING",
        conversation__contact__primary_phone_e164__in=phones,
    )  # fmt: skip
    if race and sending.exists():  # antes de crear nada
        raise Deferred("SENDING_RACE")
    contact = _contact(ctx, alias, account, phone, "")
    alert = "CONTACT_BLOCKED" if contact.is_blocked else None
    channel = policy.CONSENT_CHANNELS[account.platform]
    if alert is None and is_revoked(contact.pk, channel, "ALL_PROACTIVE", alias=alias):
        alert = "CONSENT_REVOKED"
    _, created = commands.record_echo(
        ctx, contact_id=contact.pk, channel_account_id=account.pk, external_message_id=external,
        body=body, message_type=message_type, provider_at=_when(echo), alert=alert,
        attachment=found,
    )  # fmt: skip
    if created:  # la métrica: solo la cuenta y el aviso
        logger.info("meta.webhook.echo", channel_account_id=str(account.pk), alert=alert)
    return None


def _keyword(
    ctx: TenantContext, contact_id: Any, saved: Message, platform: str, said: str,
    at: dt.datetime | None, *, confirm: bool = True,
) -> None:  # fmt: skip
    """La baja o el alta del canal de la cuenta, si el texto del cliente (`said`) es entero una
    palabra; solo un cambio real confirma, y solo con `confirm` (un hilo en `standby` no). Con la
    hora cruda del proveedor (`at`), no la del mensaje, que va acotada a «ahora» para la ventana:
    una palabra más vieja que la última no la revierte (F7b-05d). F7b-05f: sin una hora que valga
    (`at` es `None`), `consents` no cuenta un alta (decisión del propietario, #937) y una baja
    revoca igual."""
    action = keywords.action_for(ctx, said)
    if action is None:
        return
    channel = policy.CONSENT_CHANNELS[platform]  # la misma con la que la política la consulta
    where = {"contact_id": contact_id, "channel": channel, "purpose": "ALL_PROACTIVE"}
    proof = {"message_id": str(saved.pk)}
    if action == keywords.OPT_OUT:
        changed = keyword_stop(ctx, **where, said_at=at, evidence=proof)
    else:  # levanta una baja hecha con una palabra, o concede sin fila (F7b-05e); nada más
        changed = lift_keyword_stop(ctx, **where, said_at=at, evidence=proof)
    logger.info("meta.webhook.consent_keyword", action=action, changed=changed)  # sin quién
    if changed and confirm:  # la política la niega fuera de la ventana: nunca con etiqueta
        commands.queue_confirmation(
            ctx, conversation_id=saved.conversation_id, body=CONFIRMATIONS[platform][action]
        )


def instant_ms(raw: Any) -> dt.datetime | None:
    """El `timestamp` de Instagram o Messenger (un entero, en milisegundos o en segundos)."""
    if not isinstance(raw, int) or isinstance(raw, bool):
        return None
    seconds = raw // 1000 if raw >= 10**11 else raw
    return instant(str(seconds))


# MEDIA-04b: la frase fija de cada clase de adjunto (la de su `attachments[].type`).
SOCIAL_PHRASES = {kind: SOCIAL_LABELS[name] for name, kind in media.SOCIAL_KINDS.items()}


def _social_body(
    message: dict[str, Any], found: tuple[str, str | None, int] | None = None
) -> tuple[str, str]:
    """El cuerpo y el tipo. El texto visible manda; si no, con un adjunto de `media.found_social`
    con URL válida, el tipo de **su clase** (`media.TYPES`, nunca el texto del payload) y su frase
    (MEDIA-04b); si no, `UNSUPPORTED` con la etiqueta del primer adjunto, como antes."""
    text = message.get("text")
    body = clean_text(text) if isinstance(text, str) else ""
    reply = message.get("reply_to")
    if visible(body):  # el texto manda, aunque traiga un adjunto
        story = isinstance(reply, dict) and isinstance(reply.get("story"), dict)
        said = unhide(_cut(f"{STORY_REPLY}: {body}" if story else body, BODY_MAX))
        if visible(said) and shows_all(said):  # el corte no deja nada suelto; si no, un texto fijo
            return said, MessageType.TEXT
    if found is not None and found[1] is not None:
        return SOCIAL_PHRASES[found[0]], MessageType(media.TYPES[found[0]])
    listed = message.get("attachments")
    first = listed[0] if isinstance(listed, list) and listed and isinstance(listed[0], dict) else {}
    return SOCIAL_LABELS.get(str(first.get("type")), GENERIC), MessageType.UNSUPPORTED


def _identity(ctx: TenantContext, account: ChannelAccount, customer: str) -> ContactIdentity:
    """La identidad del cliente en la cuenta, o un contacto nuevo con su identidad (nunca otro
    contacto existente: ni por nombre ni por otra red). `Throttled` con el tope de la cuenta."""
    alias = require_scope(ctx)
    mine: QuerySet[ContactIdentity] = ContactIdentity.objects.using(alias).filter(
        channel_account_id=account.pk, external_id=customer
    )
    if (found := mine.first()) is not None:
        return found
    _lock(alias, f"social:{account.pk}:{customer}")
    if (found := mine.first()) is not None:
        return found  # la creó otro proceso mientras esperábamos
    _lock(alias, f"wa-cap:{account.pk}")
    if _capped(alias, account.pk):
        raise Throttled
    contact = create_contact(
        ctx, display_name=SOCIAL_NAMES[account.platform], source=Contact.Source.INBOUND_MESSAGE
    )
    ContactIdentity.objects.using(alias).bulk_create(
        [ContactIdentity(  # `bulk_create` no pasa por `save`: la organización, del contexto
            organization_id=ctx.organization_id, contact_id=contact.pk,
            channel_account_id=account.pk, platform=account.platform, external_id=customer,
        )],
        ignore_conflicts=True,
    )  # fmt: skip
    found = mine.get()  # la relectura: la que quedó, sea esta u otra
    if account.platform == "INSTAGRAM" and found.contact_id == contact.pk:  # D-F7b-06: solo ids
        emit(ctx, "contact_identity.created", aggregate_type="contact_identity",
             aggregate_id=found.pk)  # fmt: skip
    return found


def receive_social(
    ctx: TenantContext, account: ChannelAccount, kind: str, event: dict[str, Any]
) -> str | None:
    """Registra un evento ya enrutado de Instagram o Messenger. `None` si quedó registrado (o ya lo
    estaba), o el motivo por el que se ignora. `Throttled` como `receive`."""
    message = event.get("message")
    if kind == "status":
        return "STATUS_LATER"  # no llega: la ruta los pasa a `delivery.social` (F7b-05c)
    if kind != "message" or not isinstance(message, dict):
        return "REACTION" if "reaction" in event else "UNKNOWN_EVENT"
    if message.get("is_echo") is True:  # no llega: la ruta los pasa a `delivery.social`
        return "ECHO"
    if message.get("is_deleted") is True:  # lo ya registrado no se borra: se cuenta
        logger.info("meta.webhook.deleted", channel_account_id=str(account.pk))
        return "DELETED"
    found = media.found_social(message)  # MEDIA-04a: el primer medio que se baja
    body, message_type = _social_body(message, found)
    identity = _identity(ctx, account, event["sender"]["id"])
    standby = event.get("standby") is True  # otra app controla el hilo: nunca se responde
    at = instant_ms(event.get("timestamp"))  # en segundos: dos del mismo segundo empatan
    saved, created = commands.record_inbound(
        ctx, contact_id=identity.contact_id, channel_account_id=account.pk,
        external_message_id=message["mid"], body=body, message_type=message_type,
        provider_at=at, contact_identity_id=identity.pk, standby=standby,
        social_media=found[:2] if found else None,
    )  # fmt: skip
    if created and found and found[2]:  # solo el primero se baja; el resto se cuenta
        logger.info("media.extra_attachments", channel_account_id=str(account.pk), count=found[2])
    if standby:
        logger.info("meta.webhook.standby", channel_account_id=str(account.pk))
    if created:
        ingest_alerts.provider_time(at)
    if created and message_type == MessageType.TEXT:  # el texto del cliente, sin la frase fija
        said = clean_text(message["text"])  # de la respuesta a una historia
        held = standby or (  # el estado guardado: un reintento tardío no lo deshace
            Conversation.objects.using(require_scope(ctx))
            .filter(pk=saved.conversation_id, standby_since__isnull=False)
            .exists()
        )
        _keyword(ctx, identity.contact_id, saved, account.platform, said, at, confirm=not held)
    return None
