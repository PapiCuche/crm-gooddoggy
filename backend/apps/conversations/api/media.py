"""La URL firmada del medio de un mensaje (F7-09a2; ADR-008, ADR-029 §7).

`GET …/conversations/{id}/attachments/{attachment_id}/url/`: `conversations.view` y la
conversación en su alcance, `contacts.view` sobre su contacto (el medio es contenido, como el
texto: D-F6-10), y un adjunto `DONE` de un mensaje entrante de **esa** conversación cuyo archivo se
puede servir (`selectors.SERVABLE`: `message-media`, antivirus `CLEAN`, tipo del mapa canónico).
Cualquier otra cosa es el mismo 404, sin decir cuál. Sin bloqueos: es una lectura (un bloqueo
haría esperar a quien está fuera del alcance detrás de otro, y eso ya es una señal).

La URL dura `EXPIRES` segundos, con un nombre generado, el tipo del mapa y `private, no-store`
firmados; la respuesta no se guarda en caché y nunca se registra. `attachment` salvo que se pida
`?disposition=inline` (MEDIA-01) para un tipo de `media.inline`: una imagen JPEG, PNG o WebP que el
chat pinta, un audio Ogg, M4A, MP3 o AAC (MEDIA-02; AMR no: ningún navegador) o, solo con
`MEDIA_INLINE_VIDEO`, un video MP4 (MEDIA-09; 3GP no) que el chat reproduce. Otro tipo sigue
`attachment` sin avisar, también un PDF recibido (MEDIA-03, siempre
`documento.pdf`); un valor desconocido es 400 antes de mirar nada (no revela si existe).

`GET …/conversations/{id}/messages/{message_id}/file/url/` (MEDIA-05): lo mismo para el archivo
de un medio **saliente** de esa conversación (`selectors.sent_file`: `message-media-out`, `CLEAN`,
JPEG, PNG o PDF con el tipo de su mensaje) y cuyo blob sigue en el almacén; en línea, solo imagen.

Las dos suben el contador de su organización (`media_views`, C8 de ADR-054) una vez por URL
emitida, ya firmada y antes de responder; un 400, 403 o 404 no. Ninguna fila de auditoría por vista.

`POST …/conversations/{id}/media/` (F7-09b2, `multipart/form-data`): tope por persona, permiso,
alcance (404), un canal sin medios (409, F7b-16) y `Content-Length` (411, 413) **antes** de analizar
el cuerpo. La política va después de leer el formulario y antes de guardar nada: un reintento
idéntico (`commands.replayed_media`, UX-INBOX-04c) devuelve lo guardado (200) sin otro blob, aunque
la ventana ya se haya cerrado, como `record_outbound`.
Recibirlo no: el ASGI de Django lo lee entero antes de la vista, así que el tope del proxy
(`request_body` en el Caddyfile) es un requisito del despliegue. `outbound_media.Capped` corta al
pasarse; luego el tipo real (415), el antivirus (F7-15b: 422 `MEDIA_INFECTED`, o
`MEDIA_TOO_COMPLEX` si pasa sus topes, F7-15c; 503 `MEDIA_SCAN_UNAVAILABLE` sin veredicto; en
todos, nada se guarda), el blob y el comando. Ante
cualquier error, o en un reintento, el blob nuevo se borra (la vista es una transacción; el guardado
tiene otra clave). Un 422 deshace la transacción: su auditoría y su alerta las deja
`ChannelThrottleMiddleware` después (`outbound_media.infected`).
"""

import datetime as dt
import re
from collections.abc import Callable
from typing import Any

from django.core.exceptions import SuspiciousOperation
from django.http.multipartparser import MultiPartParser, MultiPartParserError
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.permissions import rbac_errors, request_context
from apps.access.selectors import can, scoped
from apps.conversations import commands, limits, media_views, outbound_media, policy, selectors
from apps.conversations.api import inputs
from apps.conversations.api.messages import REASONS, TOO_LONG, MessageSerializer, queue, shows_body
from apps.conversations.media import generated, inline
from apps.conversations.models import Conversation
from apps.files.models import File
from core import antivirus, storage
from core.api.errors import ApiError
from core.api.schema import errors
from core.observability.logging import get_logger
from core.tenancy import context

logger = get_logger(__name__)

EXPIRES = 60  # segundos (el almacén admite hasta `storage.MAX_PRESIGN_SECONDS`)
SLACK = 64 << 10  # bytes del formulario además del archivo (separadores, cabeceras y campos)
REFUSED = {
    "MEDIA_TOO_LARGE": (413, "El archivo pasa del tamaño permitido para su tipo."),
    "MEDIA_TYPE_NOT_ALLOWED": (415, "Solo imágenes JPEG o PNG y documentos PDF."),
    "LENGTH_REQUIRED": (411, "Falta la longitud del cuerpo (Content-Length)."),
    "MEDIA_INFECTED": (422, "El antivirus encontró un virus en el archivo: no se envió."),
    "MEDIA_TOO_COMPLEX": (422, "El archivo es demasiado complejo para revisarlo: no se envió."),
    "MEDIA_SCAN_UNAVAILABLE": (503, "El antivirus no respondió: no se envió nada. Reinténtalo."),
}
Finder = Callable[[Any], tuple[str, File] | None]  # la clase y el archivo que se sirven, o nada
FORM = "Un formulario multipart/form-data con un solo archivo, en `file`."


class MessageAttachmentUrlSerializer(serializers.Serializer[Any]):
    url = serializers.CharField(
        help_text="Firmada; caduca en `expires_at`. No se guarda ni se registra."
    )
    expires_at = serializers.DateTimeField()


class AttachmentUrlQuerySerializer(serializers.Serializer[Any]):
    disposition = serializers.ChoiceField(
        choices=["attachment", "inline"], default="attachment", required=False
    )


@extend_schema_view(
    get=extend_schema(
        operation_id="conversation_attachment_url",
        tags=["conversations"],
        parameters=[
            OpenApiParameter(
                "disposition",
                str,
                enum=["attachment", "inline"],
                default="attachment",
                description="`inline` solo cambia algo si el adjunto dice `inline` (una imagen "
                "JPEG, PNG o WebP, un audio Ogg, M4A, MP3 o AAC y, si el despliegue lo permite, un "
                "video MP4); cualquier otro tipo, AMR y 3GP incluidos, sale como adjunto.",
            ),
        ],
        responses={200: MessageAttachmentUrlSerializer, **errors(400, 401, 403, 404)},
        description="Una URL firmada de corta vida (60 s) para el medio de un mensaje: como "
        "adjunto, o en línea si se pide y el adjunto dice `inline`, con el tipo real del "
        "archivo y sin caché. Pide "
        "`conversations.view` sobre la conversación y `contacts.view` sobre su contacto. Solo "
        "un adjunto `DONE` cuyo archivo pasó el antivirus. 404 en cualquier otro caso: no "
        "existe, es de otra organización o conversación, queda fuera del alcance o no se puede "
        "servir.",
    ),
)
class AttachmentUrlView(APIView):
    required_permissions = {"GET": "conversations.view"}

    def get(self, request: Request, **kwargs: Any) -> Response:
        def served(conversation_id: Any) -> tuple[str, File] | None:
            found = selectors.servable(conversation_id, kwargs["attachment_id"])
            return None if found is None else (found[0].kind, found[1])

        return _signed(request, kwargs["conversation_id"], served)


@extend_schema_view(
    get=extend_schema(
        operation_id="conversation_message_file_url",
        tags=["conversations"],
        parameters=[
            OpenApiParameter(
                "disposition",
                str,
                enum=["attachment", "inline"],
                default="attachment",
                description="`inline` solo cambia algo para una imagen JPEG o PNG; un PDF sale "
                "siempre como adjunto.",
            ),
        ],
        responses={200: MessageAttachmentUrlSerializer, **errors(400, 401, 403, 404)},
        description="MEDIA-05: una URL firmada de corta vida (60 s) para el archivo de un medio "
        "**saliente** (la imagen o el PDF que envió el equipo), con los mismos permisos, alcance "
        "y 404 que `…/attachments/{id}/url/`: solo un archivo propio de un envío que pasó el "
        "antivirus y sigue en el almacén.",
    ),
)
class MessageFileUrlView(APIView):
    required_permissions = {"GET": "conversations.view"}

    def get(self, request: Request, **kwargs: Any) -> Response:
        def served(conversation_id: Any) -> tuple[str, File] | None:
            found = selectors.sent_file(conversation_id, kwargs["message_id"])
            # Un blob que ya no está (purgado o perdido) es el mismo 404, nunca una URL rota. En S3,
            # `head` da `None` solo si el rol puede listar el bucket (`s3:ListBucket`); sin ese
            # permiso S3 responde 403 y la ruta, 500.
            gone = found is None or storage.storage().head(found[1].storage_key) is None
            return None if gone else found

        return _signed(request, kwargs["conversation_id"], served)


def _signed(request: Request, conversation_id: Any, find: Finder) -> Response:
    """La URL firmada de lo que `find` sirva en esa conversación, tras el permiso (`HasPermission`),
    el alcance y `shows_body`; si no, el mismo 404."""
    ectx = request_context(request)
    assert ectx is not None  # noqa: S101 — `HasPermission` ya lo comprobó
    query = AttachmentUrlQuerySerializer(data=request.query_params)
    query.is_valid(raise_exception=True)  # antes de buscar: un 400 no dice si existe
    mine = scoped(ectx, "conversations.view", Conversation.objects.all())
    found = mine.filter(pk=conversation_id).first()
    served = find(found.pk) if found is not None and shows_body(ectx, found) else None
    if served is None:  # desconocido, ajeno, fuera del alcance o sin servir: el mismo 404
        raise NotFound
    kind, file = served
    shown = query.validated_data["disposition"] == "inline" and inline(file.mime_type)
    url = storage.storage().presign_get(
        file.storage_key, expires_in=EXPIRES, content_type=file.mime_type,
        filename=generated(kind, file.mime_type),
        disposition="inline" if shown else "attachment",
    )  # fmt: skip
    media_views.count(context.require(), kind)  # C8: tras todo y antes de responder; falla cerrado
    expires_at = timezone.now() + dt.timedelta(seconds=EXPIRES)
    response = Response(MessageAttachmentUrlSerializer({"url": url, "expires_at": expires_at}).data)
    response["Cache-Control"] = storage.PRIVATE_CACHE
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _refuse(code: str) -> ApiError:
    return ApiError(code, *REFUSED[code])


def _read(request: Request, handler: outbound_media.Capped) -> dict[str, Any]:
    """Los campos del formulario (cada uno una vez); el archivo queda en `handler.sink`."""
    length = request.META.get("CONTENT_LENGTH") or ""
    if not re.fullmatch(r"[0-9]{1,12}", length):  # `chunked` no se acota solo
        raise _refuse("LENGTH_REQUIRED")
    if int(length) > handler.limit + SLACK:  # sin leer nada
        raise _refuse("MEDIA_TOO_LARGE")
    raw = request._request
    try:
        fields, _ = MultiPartParser(request.META, raw, [handler], raw.encoding or "utf-8").parse()
    except MultiPartParserError, SuspiciousOperation:
        raise serializers.ValidationError({"file": [FORM]}) from None
    if handler.refused == "MEDIA_TOO_LARGE":
        raise _refuse("MEDIA_TOO_LARGE")
    if handler.refused or handler.sink is None:
        raise serializers.ValidationError({"file": [FORM]})
    twice = sorted(name for name, values in fields.lists() if len(values) > 1)
    if twice:
        raise serializers.ValidationError(dict.fromkeys(twice, ["Una sola vez."]))
    return fields.dict()


@extend_schema_view(
    post=extend_schema(
        operation_id="conversation_media_send",
        tags=["conversations"],
        request={"multipart/form-data": inputs.SendMediaFormSerializer},
        responses={
            200: MessageSerializer,
            202: MessageSerializer,
            **errors(400, 401, 403, 404, 409, 411, 413, 415, 422, 429, 503),
        },
        description="Pone en cola una imagen (JPEG, PNG) o un PDF para el cliente, con la "
        "política del texto; idempotente por `client_message_id` (202; 200 con el mismo "
        "archivo). Pide `messages.send` y `conversations.view`. El archivo pasa por el "
        "antivirus antes de guardarse. En Instagram y Messenger el pie sale aparte, como un "
        "segundo mensaje, cuando Meta acepta el adjunto (MEDIA-07b). 400 `UNVERIFIED_CONTENT`: "
        "el pie de foto lleva la marca `[verificar]`; 400 `TEXT_TOO_LONG_FOR_CHANNEL`: el pie "
        "pasa el tope de texto del canal, antes de guardar. 409: la política, "
        "`CLIENT_MESSAGE_ID_TAKEN` o `MEDIA_NOT_SUPPORTED_BY_CHANNEL` (un canal sin medios, "
        "antes de leer el archivo); 411 sin `Content-Length`; 413 `MEDIA_TOO_LARGE` (el tope "
        "del tipo en el canal); 415 `MEDIA_TYPE_NOT_ALLOWED` (el tipo real, o uno que el canal "
        "no admite); 422 `MEDIA_INFECTED` o `MEDIA_TOO_COMPLEX` (pasa los topes del antivirus: "
        "no se pudo revisar entero); 429 `RATE_LIMITED`; 503 `MEDIA_SCAN_UNAVAILABLE` (sin "
        "veredicto: nada se guardó, reintentar).",
    ),
)
class SendMediaView(APIView):
    required_permissions = {"POST": ("messages.send", "conversations.view")}

    def post(self, request: Request, **kwargs: Any) -> Response:
        ectx, tenant = request_context(request), context.current()
        assert ectx is not None and tenant is not None  # noqa: S101 — `HasPermission` ya lo comprobó
        mine = scoped(ectx, "conversations.view", Conversation.objects.all())
        found = mine.filter(pk=kwargs["conversation_id"]).first()
        if found is None or not can(ectx, "messages.send", found):  # antes de leer el cuerpo
            raise NotFound
        decision = selectors.messaging_decision(found, purpose=policy.CUSTOMER_REPLY, sender="USER")
        platform = found.channel_account.platform
        caps = limits.media_caps(platform)  # MEDIA-07: los tipos y topes del canal
        if not caps:  # F7b-16; también el comando
            code = decision.reason or "MEDIA_NOT_SUPPORTED_BY_CHANNEL"  # ahí no hay medio guardado
            raise ApiError(code, 409, REASONS[code])
        handler = outbound_media.Capped(max(caps.values()))
        try:
            wanted = inputs.SendMediaSerializer(data=_read(request, handler))
            wanted.is_valid(raise_exception=True)
            assert handler.sink is not None  # noqa: S101 — `_read` lo exige
            data = wanted.validated_data
            with rbac_errors():  # el comando vuelve a comprobar `messages.send` y su alcance
                again = commands.replayed_media(
                    tenant, conversation_id=found.pk, client_message_id=data["client_message_id"],
                    caption=data.get("caption"), sha256=handler.sink.digest.hexdigest(),
                )  # fmt: skip
            if again is None and decision.reason is not None:  # antes de guardar; y el comando
                raise ApiError(decision.reason, 409, REASONS[decision.reason])
            if again is None and not limits.fits(platform, data.get("caption") or ""):
                raise ApiError("TEXT_TOO_LONG_FOR_CHANNEL", 400, TOO_LONG)  # y el comando
            if again is None:
                prepared = outbound_media.prepare(tenant, handler.sink, handler.file_name, caps)
        except outbound_media.Refused as refused:
            if isinstance(refused, outbound_media.Infected):  # para auditarlo tras deshacer
                request._request.media_infected = (found.pk, refused.signature)
            raise _refuse(refused.code) from None
        except antivirus.Unavailable as error:  # sin veredicto: nada se guardó
            logger.warning("media.outbound_scan_unavailable", conversation_id=str(found.pk),
                           error=str(error))  # fmt: skip
            raise _refuse("MEDIA_SCAN_UNAVAILABLE") from None
        finally:  # también en un reintento o un 409: el temporal se cierra (y se borra)
            if handler.sink is not None:
                handler.sink.file.close()
        if again is not None:  # el mismo mensaje y el mismo cuerpo que la primera respuesta
            shown = MessageSerializer(again, context={"show_body": shows_body(ectx, found)})
            return Response(shown.data, status=200)
        try:  # la vista es una transacción: cualquier error la deshace, y el blob sobra
            caption = wanted.validated_data.get("caption")
            message, created = queue(
                found, body=caption or outbound_media.LABELS[prepared.kind], media=prepared,
                client_message_id=wanted.validated_data["client_message_id"],
            )  # fmt: skip
            shown = MessageSerializer(message, context={"show_body": shows_body(ectx, found)})
            response = Response(shown.data, status=202 if created else 200)
        except BaseException:  # también cada 4xx tras el comando: aquí todos son excepciones
            outbound_media.discard(prepared)
            raise
        if not created:  # un reintento: el mensaje guardado tiene su propio archivo
            outbound_media.discard(prepared)
        return response
