"""El adaptador de Messenger e Instagram (F7b-05a; ADR-035 §6): `POST /<versión>/<PAGE_ID>/messages`
por `core.http` con la versión de `META_GRAPH_VERSION` (D-F7-08). Instagram con Facebook Login envía
por la página vinculada (`external_parent_id`); Messenger, por su página.

El destinatario es el PSID o el IGSID de la identidad de la conversación (`Claim.recipient`). Con la
ventana de 24 h cerrada, solo sale lo que la política marcó `HUMAN_AGENT_TAG` (`messaging_type =
MESSAGE_TAG`, `tag = HUMAN_AGENT`); lo demás va como `RESPONSE`.

Un medio (MEDIA-07, ADR-054 §4) se sube antes por la Attachment Upload API (`POST
/<PAGE_ID>/message_attachments`, multipart `filedata`, `is_reusable=false`; Instagram con
`platform=instagram`) con el token de la página, nunca por una URL nuestra; el envío lleva solo su
`attachment_id`, que no se guarda ni se registra. Como en WhatsApp: un blob que no es el guardado
(otro `sha256`) o fuera de la tabla del canal no sale, y subir no llega al cliente, así que un fallo
de red, un 5xx, un 429 o un código de límite de la subida es `TemporaryChannelError` (se repite
con otro id); cualquier otro 4xx es `FAILED`: por su `code`, o `PROVIDER_REJECTED` con el estado
HTTP si no trae uno legible. Sin pie de foto (Meta no lo admite en el adjunto).

Meta no deduplica: como en WhatsApp, un fallo antes de enviar es `TemporaryChannelError` y un tiempo
agotado o un corte es `AmbiguousChannelError`. El POST no repite una lectura ni espera un
`Retry-After` (urllib3 no reintenta un POST salvo al conectar; una prueba lo fija) y corre fuera de
toda transacción. Un error de Meta se clasifica por `code` y `error_subcode` (`classify`), **nunca**
por el estado HTTP (la API de páginas manda el `190` con 400 o con 401), salvo que un límite con un
5xx no se reintenta (F7b-19): el texto de Meta nunca se guarda ni se registra.
"""

import hashlib
import json
import re
from typing import Any

from django.conf import settings

from apps.conversations.channels import (
    AmbiguousChannelError,
    Claim,
    Media,
    SendResult,
    TemporaryChannelError,
)
from apps.conversations.limits import fits, media_caps  # la tabla de ADR-035 §7, también al encolar
from apps.conversations.models import EXTERNAL_ID, META_ID
from apps.conversations.outbound_media import LABELS
from apps.conversations.whatsapp import UPLOAD_SECONDS, admit, error_detail, field_at
from core import http, storage
from core.observability.logging import get_logger

logger = get_logger(__name__)
MID = r"^[!-~]{1,200}$"  # el `message_id` de Meta: ASCII visible (`messages.external_message_id`)
WINDOW = (2018278, 2534022)  # los subcódigos de `10` que dicen «fuera de la ventana» [S26]
ACCESS_OFF = (200, 2534041)  # el titular apagó «Allow access to messages» (Instagram)
# Límites de tasa, pasajeros: de la app, de la llamada y de la página (`4`, `17`, `613`, `32`) y
# los de uso del negocio de Pages, Instagram y Messenger (`80001`, `80002`, `80006`, F7b-06i).
TOO_FAST = (4, 17, 32, 613, 80001, 80002, 80006)
SERVER = (1, 2)  # error desconocido o servicio no disponible de Meta: pudo haberse enviado
CODES = {190: "TOKEN_INVALID", 551: "RECIPIENT_UNREACHABLE"}
ATTACHMENT = {"IMAGE": "image", "DOCUMENT": "file"}  # `message.attachment.type` [M5]


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def classify(code: Any, subcode: Any) -> str:
    """El código propio de un error de la API de páginas (ADR-035 §6): un `10` o un `200` sin el
    subcódigo de §6 es `PROVIDER_REJECTED`; sin `code` legible, `PROVIDER_ERROR` (no se sabe)."""
    code, subcode = _int(code), _int(subcode)
    if code is None or code in SERVER:
        return "PROVIDER_ERROR"
    if code in TOO_FAST:
        return "RATE_LIMITED"
    if code == 10 and subcode in WINDOW:
        return "WINDOW_CLOSED"
    if (code, subcode) == ACCESS_OFF:
        return "MESSAGES_ACCESS_OFF"
    return CODES.get(code, "PROVIDER_REJECTED")


def _upload(base: str, token: str, claim: Claim, media: Media) -> str | SendResult:
    """Sube el blob a la página y devuelve su `attachment_id`, o el rechazo. El almacén, la red, un
    5xx o un límite que fallan: se repite (nada llegó al cliente)."""
    cap = media_caps(claim.platform).get(media.kind)
    if cap is None:
        return SendResult(False, reason="ADAPTER_REJECTED")
    try:
        with storage.storage().open(media.key) as blob:
            data = blob.read(cap + 1)
    except Exception:
        raise TemporaryChannelError from None
    if len(data) > cap or hashlib.sha256(data).hexdigest() != media.sha256:
        return SendResult(False, reason="ADAPTER_REJECTED")
    kind = {"type": ATTACHMENT[media.kind], "payload": {"is_reusable": False}}
    fields: dict[str, Any] = {"message": json.dumps({"attachment": kind})}
    if claim.platform == "INSTAGRAM":  # [M8]
        fields["platform"] = "instagram"
    body, form = http.form(fields | {"filedata": (media.name, data, media.mime)})
    auth = {"Authorization": f"Bearer {token}", "Content-Type": form}
    try:
        with http.deadline(UPLOAD_SECONDS):  # un servidor que gotea no la alarga sin fin
            reply = http.request("POST", f"{base}/message_attachments", headers=auth, body=body)
    except Exception:
        raise TemporaryChannelError from None
    if reply.status != 200:
        code = field_at(reply.data, "error", "code")
        subcode = field_at(reply.data, "error", "error_subcode")
        reason, detail = classify(code, subcode), error_detail(code, subcode)
        if reply.status >= 500 or reply.status == 429 or reason == "RATE_LIMITED":
            raise TemporaryChannelError(detail)  # la subida nunca llega al cliente
        if detail is None:  # un 4xx sin `code` legible (un 413 del proxy, HTML): con su estado
            return SendResult(False, reason="PROVIDER_REJECTED", detail=str(reply.status))
        return SendResult(False, reason=reason, detail=detail)
    found = field_at(reply.data, "attachment_id")
    if not isinstance(found, str) or not re.fullmatch(META_ID, found):
        raise TemporaryChannelError
    return found


class PageAdapter:
    def send(self, claim: Claim) -> SendResult:
        if not settings.META_ENABLED or claim.credential is None:
            return SendResult(False, reason="CHANNEL_UNAVAILABLE")
        media = claim.media
        if not fits(claim.platform, claim.body) or (
            media is not None and claim.body != LABELS[media.kind]
        ):  # un pie de foto nunca se pierde en silencio: el comando ya lo rechaza
            return SendResult(False, reason="ADAPTER_REJECTED")
        if not re.fullmatch(EXTERNAL_ID, claim.recipient):  # sin identidad en esta cuenta
            return SendResult(False, reason="RECIPIENT_UNREACHABLE")
        page = claim.parent_id if claim.platform == "INSTAGRAM" else claim.phone_number_id
        if page is None or not re.fullmatch(META_ID, page):
            raise ValueError("identificador de Meta no válido")  # nunca cambia la ruta de la URL
        base = f"https://{settings.META_GRAPH_HOST}/{settings.META_GRAPH_VERSION}/{page}"
        body: dict[str, Any] = {
            "recipient": {"id": claim.recipient}, "messaging_type": "RESPONSE",
            "message": {"text": claim.body},
        }  # fmt: skip
        if claim.echo_token is not None:  # nuestra ficha: así se reconoce el eco (ADR-035 §6)
            body["message"]["metadata"] = claim.echo_token
        if claim.human_agent:  # solo una persona, con la función aprobada (la política lo decide)
            body |= {"messaging_type": "MESSAGE_TAG", "tag": "HUMAN_AGENT"}
        token = admit(claim)
        if isinstance(token, SendResult):
            return token
        try:
            if media is not None:  # fuera del `except` de abajo: la subida no es ambigua
                found = _upload(base, token, claim, media)
                if isinstance(found, SendResult):
                    return found
                del body["message"]["text"]  # solo su id: nunca una URL ni el pie
                payload = {"attachment_id": found}
                body["message"]["attachment"] = {"type": ATTACHMENT[media.kind], "payload": payload}
            try:
                reply = http.request(
                    "POST", f"{base}/messages", headers={"Authorization": f"Bearer {token}"},
                    json=body,
                )  # fmt: skip
            except Exception as error:  # se clasifica; el texto del error puede llevar la URL
                if http.never_connected(error):
                    raise TemporaryChannelError from None
                logger.warning("channel.page_send_ambiguous", message_id=str(claim.message_id))
                raise AmbiguousChannelError from None
        finally:
            del token
        if reply.status == 200:
            mid = field_at(reply.data, "message_id")
            if isinstance(mid, str) and re.fullmatch(MID, mid):
                return SendResult(True, mid)
            raise AmbiguousChannelError  # Meta lo aceptó (200) y no dijo con qué id
        code = field_at(reply.data, "error", "code")
        subcode = field_at(reply.data, "error", "error_subcode")
        reason, detail = classify(code, subcode), error_detail(code, subcode)
        # Pudo haberse enviado: no se reenvía a ciegas. F7b-19: un 5xx con un código de límite
        # tampoco (Meta no documenta que no lo aceptara), antes que el reintento del límite.
        if reason == "PROVIDER_ERROR" or (reason == "RATE_LIMITED" and reply.status >= 500):
            raise AmbiguousChannelError
        if reason == "RATE_LIMITED":  # Meta no lo aceptó: se reintenta con espera
            raise TemporaryChannelError(detail)  # F7b-17: su código, si se agotan los reintentos
        return SendResult(False, reason=reason, detail=detail)
