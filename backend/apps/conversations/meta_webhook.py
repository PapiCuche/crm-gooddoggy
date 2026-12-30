"""El webhook público de Meta (F7-03a; ADR-029 §3): `GET` y `POST /webhooks/meta/`.

Una vista de Django, no de DRF: fuera de `api/` y del espacio de tenant, sin sesión, sin CSRF
(`csrf_exempt`) y sin permisos de la API; la firma de Meta es lo único que autentica. La declara
`WEBHOOKS` en la auditoría del URLconf (`tests/test_access_api.py`). Con `META_ENABLED` apagado la
ruta no existe (404 como cualquier ruta desconocida: ni siquiera revela que está).

`GET` (suscripción): `hub.mode=subscribe` y `hub.verify_token` iguales, en tiempo constante, al
`META_WEBHOOK_VERIFY_TOKEN`; devuelve solo `hub.challenge` como texto plano (letras y dígitos,
hasta 128), nunca otra cosa. Todo lo demás, `403` vacío y sin distinguir la causa.

`POST` (eventos), en este orden: (1) leer el cuerpo **crudo**, como mucho `BODY_MAX` bytes (más es
`413`, sin leer más de ese tope más uno, y se registra); (2) la firma `X-Hub-Signature-256`
(`sha256=<64 hex>`, HMAC-SHA256 del cuerpo crudo) contra **cada** secreto de `META_APP_SECRETS`,
sin cortar al primero y con el mismo trabajo se envíe lo que se envíe: ausente, mal formada o
inválida es `401` vacío; (3) solo ahora, parsear y validar el esquema. Un cuerpo firmado que no se
puede parsear o no cumple el esquema es `200` (se cuenta y no se procesa: repetirlo no lo arregla);
(4) guardar cada ítem (`ingress.store`) y responder `200` solo cuando todos están guardados o
registrados como rechazados. Ningún registro lleva el cuerpo, la firma ni el token.

Los topes son los de Meta (F7-11b, consultado el 2026-11-13): «Event Notifications are aggregated
and sent in a batch with a maximum of 1000 updates» (developers.facebook.com/docs/graph-api/
webhooks/getting-started) y «Webhook payloads can be up to 3 MB» (developers.facebook.com/docs/
whatsapp/cloud-api/guides/set-up-webhooks); lo que no recibe un `200` lo reintenta «for up to
7 days». Una «actualización» es muy probablemente un cambio, que puede traer varias filas
(mensajes y estados): `MAX_ITEMS` es cinco veces el máximo documentado y lo que de verdad acota el
trabajo es el cuerpo (3 MiB, y el proxy antes). Solo una cuenta absurda, más de `MAX_ITEMS` en
alguna lista o en total, es `503` sin guardar nada: nunca un `200` que pierda una parte del lote.

Instagram y Messenger (F7b-04b, ADR-035 §4) llegan por la misma ruta y la misma firma: `parse`
despacha por `object` (`page`, `instagram`). Cada evento de `entry[].messaging[]` o `standby[]` es
un ítem con `entry.id` como id de enrutado y una clave **por cuenta** (F7b-04d; ADR-040,
que enmienda ADR-035 §4): `fb:msg:<page>:<mid>`, `ig:msg:<igid>:<mid>`, `ig:read:<igid>:<mid>`, un
borrado `…:del:<cuenta>:<mid>`, `fb:read:<page>:<psid>:<watermark>`, `fb:delivery:…` y lo demás
`…:other:<cuenta>:<resumen>` (`k1:<HMAC>`, F7b-04e). Dos cuentas conectadas que se escriben
reciben el mismo `mid` (eco en una, entrante en la otra) y cada una guarda el suyo. Las URL de las
historias se quitan **antes** de guardar: Meta prohíbe guardar esa media.

La coexistencia con la app WhatsApp Business (F7-13f, ADR-032 §3): un ítem por eco
(`wa:echo:<id>`), por trozo de historial (`wa:history:<número>:<fase>:<orden>:<resumen>`, o
`…:declined:<entry.time>`), por contacto y acción (`wa:contact:<número>:<resumen con clave del
BSUID>:<acción>:<hora>`) y por evento de cuenta (`account`, con el WABA de `waba_info`:
`wa:account_update:<WABA>:<entry.time>:<resumen>`). Sin `entry.time` válido, la hora de recepción
en segundos (F7-13d3). Los demás `account_update` siguen como `other`.

El resumen del BSUID y el de un cambio `other` de WhatsApp son un HMAC con una clave del servidor
(`core.sealed.digest`, F7-13d4): un `sha256` sin clave se podía comprobar contra un BSUID o un
teléfono conocidos (ADR-032 §10). La `0088` evita que un contacto ya guardado con la clave anterior
(`sha256`) se guarde otra vez con la nueva. En todas las clases de WhatsApp, `payload_hash` es el
`sha256` de la clave, no del payload (`0092`, F7-13d9; `0094`, F7-13d10). Desde F7-13d11 el
`wamid` de la clave de un mensaje, un estado o un eco también es un HMAC con clave del servidor
(`wa:msg:<resumen>`, `wa:status:<resumen>:<estado>`, `wa:echo:<resumen>`): en la forma de Meta es
base64 de un registro con el teléfono del cliente. La `0097` evita que un evento ya guardado con
la clave anterior (el `wamid` en claro) se guarde otra vez con la nueva. El resumen de un `other`
de Instagram o Messenger también es un HMAC con clave del servidor, con la marca `k1:` que la forma
anterior (32 hexadecimales tras la cuenta) nunca tiene, y su `payload_hash` el `sha256` de la clave
(F7b-04e, `0106` y `0107`): un PSID o un IGSID conocidos ya no se comprueban con un `sha256` del
evento, y la `0107` nunca confunde una clave nueva con una anterior.
"""

import hashlib
import hmac
import json
import math
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from django.conf import settings
from django.db import DatabaseError
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.views.decorators.csrf import csrf_exempt

from apps.conversations import ingest_alerts, ingress
from apps.conversations.models import EXTERNAL_ID, HIST, META_ID
from core import sealed
from core.observability.logging import get_logger

logger = get_logger(__name__)
BODY_MAX = 3 << 20  # 3 MiB: «Webhook payloads can be up to 3 MB»
SIGNATURE = re.compile(r"sha256=([0-9a-fA-F]{64})")
CHALLENGE = re.compile(r"[A-Za-z0-9]{1,128}")
ID = re.compile(META_ID)
FIELD = re.compile(r"[a-z_]{1,64}")
OBJECT = "whatsapp_business_account"
SOCIAL = {"page": ("MESSENGER", "fb"), "instagram": ("INSTAGRAM", "ig")}  # ADR-035 §4
PERSON = re.compile(EXTERNAL_ID)  # el PSID o el IGSID, y la cuenta en el evento
MAX_ITEMS, MAX_DEPTH = 5000, 16  # 5 × «a batch with a maximum of 1000 updates»
MAX_ENTRIES = MAX_CHANGES = MAX_ROWS = MAX_ITEMS  # ninguna lista corta antes que el total
ID_MAX, TEXT_MAX, KEY_PART_MAX = 200, 8192, 300
# La clave social más larga con un `mid`: `ig:read:` + la cuenta (`META_ID`, 30) + `:` + 300 = 339,
# dentro de los 700 de `webhook_ingress.event_key` (prueba con los dos ids al máximo). La marca de
# agua de Messenger (milisegundos) se acota a 15 dígitos: con la cuenta y el PSID, 12 + 30 + 1 + 100
# + 1 + 15 = 159. Sin tope, un entero enorme rompería el CHECK de la clave y con él todo el lote.
WATERMARK_MAX = 10**15
KEYED = "k1:"  # F7b-04e: la marca del resumen con clave de un `other` social (la `0107` la respeta)
PROFILE_NAME_MAX = 200  # el nombre de perfil que viaja en el ítem; `inbound` lo recorta a 100
COEXISTENCE = ("smb_message_echoes", "history", "smb_app_state_sync")  # F7-13f, ADR-032 §3
ACCOUNT_EVENTS = ("PARTNER_ADDED", "PARTNER_REMOVED", "ACCOUNT_OFFBOARDED", "ACCOUNT_RECONNECTED")
CHUNK_MAX = 10**6  # `chunk_order`: un entero acotado, que cabe en la clave
TIME_MAX = 10**13  # `entry.time` en la clave: segundos (o milisegundos), acotado


class Invalid(Exception):  # noqa: N818 — un cuerpo firmado que no es lo que Meta envía
    """El cuerpo no cumple el esquema. Solo lleva un motivo corto y fijo, nunca el contenido."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Overflow(Exception):  # noqa: N818 — un lote firmado de un tamaño absurdo
    """Más de `MAX_ITEMS` en alguna lista o en total: no se guarda nada y Meta reintenta (`503`).
    Solo lleva la lista que lo superó, nunca el contenido."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Item:
    """Un ítem lógico del evento: lo que F7-03b guardará en una fila. `key` deduplica."""

    kind: str  # `message`, `status`, `other` y los de la coexistencia (`echo`, `history`…)
    key: str
    waba_id: str | None  # solo WhatsApp
    phone_number_id: str | None
    payload: dict[str, Any]
    platform: str = "WHATSAPP"
    routing_id: str | None = None  # Instagram y Messenger: el `entry.id` (la cuenta)


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= limit or not value.isprintable():
        raise Invalid("text")
    return value


def _quote(value: Any, limit: int) -> str:
    """Un id o un estado de Meta como parte de la clave de deduplicación: cualquier cadena de 1 a
    `limit` caracteres, codificada con `%XX` para que `:` (el separador) no tenga dos lecturas
    (`a:b` + `c` frente a `a` + `b:c`) y un carácter raro nunca haga perder un mensaje."""
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        raise Invalid("id")
    try:
        encoded = quote(value, safe="")
    except UnicodeEncodeError:  # un sustituto suelto: no es texto
        raise Invalid("id") from None
    if len(encoded) > KEY_PART_MAX:
        raise Invalid("id")
    return encoded


def _wamid(value: Any) -> str:
    """El `wamid` en la clave (F7-13d11): un HMAC con clave del servidor de su forma codificada,
    nunca el id. El mismo id da la misma clave hasta que rota la clave maestra (ADR-022 §5)."""
    return sealed.digest("ingress.wa_wamid", _quote(value, ID_MAX).encode())


def _mid(value: Any) -> Any:
    """El `mid` de un mensaje será su `external_message_id`: imprimible y sin espacios en los
    extremos, como exige `record_inbound`. Si no, se descarta aquí y no se reintenta en vano."""
    if isinstance(value, str) and (value != value.strip() or not value.isprintable()):
        raise Invalid("mid")
    return _unreserved(value)


def _unreserved(value: Any) -> Any:
    """F7-13j2: `hist:` es el espacio de los ids importados (`HIST`); nada en vivo lo usa."""
    if isinstance(value, str) and value.startswith(HIST):
        raise Invalid("mid")
    return value


def _deep(value: Any) -> bool:
    """¿Supera `MAX_DEPTH` de anidamiento? Sin recursión: el cuerpo es de quien lo envía."""
    stack = [(value, 1)]
    while stack:
        found, depth = stack.pop()
        if isinstance(found, dict | list):
            if depth > MAX_DEPTH:
                return True
            stack.extend(
                (child, depth + 1)
                for child in (found.values() if isinstance(found, dict) else found)
            )
    return False


def _no_constant(name: str) -> None:
    """`NaN` e `Infinity` no son JSON: Python los acepta, y la base (`jsonb`) no los guarda."""
    raise ValueError(name)


def _message(waba: str, number: str, message: dict[str, Any]) -> Item:
    if _text(message.get("type"), 32) == "text":
        text = message.get("text")
        body = text.get("body") if isinstance(text, dict) else None
        # El texto del cliente es de quien lo escribe: saltos de línea, tabuladores, espacios duros
        # y uniones de emoji son normales. Aquí solo el tipo y el tamaño; limpiarlo es de F7-04.
        if not isinstance(body, str) or not 1 <= len(body) <= TEXT_MAX:
            raise Invalid("text")
    return Item(
        "message", f"wa:msg:{_wamid(_unreserved(message.get('id')))}", waba, number, message
    )


def _status(waba: str, number: str, status: dict[str, Any]) -> Item:
    state = _quote(status.get("status"), 32)
    key = f"wa:status:{_wamid(_unreserved(status.get('id')))}:{state}"
    return Item("status", key, waba, number, status)


def _profiles(contacts: Any) -> dict[Any, str]:
    """El nombre de perfil de cada `wa_id` del cambio (`contacts[].profile.name`): solo cadenas y
    acotado; limpiarlo es de F7-04 (`inbound.profile_name`). Lo que no sea lista, se ignora."""
    found: dict[Any, str] = {}
    for contact in contacts[:MAX_ROWS] if isinstance(contacts, list) else []:
        profile = contact.get("profile") if isinstance(contact, dict) else None
        name = profile.get("name") if isinstance(profile, dict) else None
        if isinstance(name, str) and isinstance(contact.get("wa_id"), str):
            found[contact["wa_id"]] = name[:PROFILE_NAME_MAX]
    return found


def _user_id_seen(contacts: Any, message: dict[str, Any]) -> bool:
    """¿El cambio trae algún BSUID (`contacts[].user_id` o `messages[].from_user_id`)? Solo el
    sí o el no: el id es un dato personal y nunca se copia (F7-14)."""
    rows = contacts[:MAX_ROWS] if isinstance(contacts, list) else []
    found = [message.get("from_user_id")] + [c.get("user_id") for c in rows if isinstance(c, dict)]
    return any(isinstance(user, str) and user for user in found)


def _sender(message: dict[str, Any], contacts: Any, names: dict[Any, str]) -> None:
    """Lo que el ítem de un mensaje añade sobre su remitente. `user_id_seen` se escribe siempre
    (F7-14b2): el del cuerpo nunca sobrevive, y solo es cierto sin `from` y con algún BSUID. Un
    `from` infinito (`1e999`) se guarda como texto: `ingress.clean` lo dejaría nulo e `inbound` lo
    contaría sin teléfono (`NO_PHONE`); es un `from` presente y mal formado (`BAD_PHONE`)."""
    sender = message.get("from")
    message["user_id_seen"] = sender in (None, "") and _user_id_seen(contacts, message)
    if isinstance(sender, float) and not math.isfinite(sender):
        message["from"] = str(sender)
    elif isinstance(sender, str) and sender and (profile := names.get(sender)):
        message["profile_name"] = profile  # el nombre de perfil va por `wa_id`


def _parent(waba: str, value: dict[str, Any]) -> str:
    """El WABA de un evento de cuenta de la coexistencia: `waba_info.waba_id`. Un `PARTNER_*` lo
    trae siempre y su `entry.id` es una cartera del socio, no un WABA ([S9]): sin él se descarta y
    nunca se enruta por `entry.id`. `ACCOUNT_OFFBOARDED` y `ACCOUNT_RECONNECTED` traen solo
    `event`: su `entry.id` (SIN CONFIRMAR que sea el WABA; lo confirma la Graph API)."""
    info = value.get("waba_info")
    found = info.get("waba_id") if isinstance(info, dict) else None
    if found is None and not value["event"].startswith("PARTNER_"):
        return waba
    if not isinstance(found, str) or not ID.fullmatch(found):
        raise Invalid("waba_info")
    return found


def _at(value: Any) -> int:
    """`entry.time` para la clave de un evento de cuenta o de un rechazo del historial: dos eventos
    iguales en otro momento son dos ítems. Sin él o mal formado, la hora de recepción en segundos
    (F7-13d3): lo peor es un duplicado inofensivo (otra degradación y otra lectura de Meta), no un
    evento perdido como repetido ni descartado."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < TIME_MAX:
        return value
    return int(time.time())


def _bounded(value: Any, high: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= high:
        raise Invalid("history")
    return value


def _echo(waba: str, number: str, echo: dict[str, Any], at: Any) -> Item:
    _text(echo.get("type"), 32)
    return Item("echo", f"wa:echo:{_wamid(_mid(echo.get('id')))}", waba, number, echo)


def _chunk(waba: str, number: str, chunk: dict[str, Any], at: Any) -> Item:
    """Un trozo de historial, entero (puede traer miles de mensajes: lo valida F7-13j), o el
    rechazo del negocio a compartirlo (`errors` sin `metadata`, el `2593109`)."""
    if "metadata" not in chunk and isinstance(chunk.get("errors"), list):
        key = f"wa:history:{number}:declined:{_at(at)}"  # un segundo rechazo no se pierde
        return Item("history_declined", key, waba, number, chunk)
    meta = chunk.get("metadata")
    if not isinstance(meta, dict) or not isinstance(chunk.get("threads"), list):
        raise Invalid("history")
    phase, order = _bounded(meta.get("phase"), 2), _bounded(meta.get("chunk_order"), CHUNK_MAX)
    _bounded(meta.get("progress"), 100)
    digest = hashlib.sha256(json.dumps(chunk, sort_keys=True).encode()).hexdigest()[:32]
    return Item("history", f"wa:history:{number}:{phase}:{order}:{digest}", waba, number, chunk)


def _contact(waba: str, number: str, row: dict[str, Any], at: Any) -> Item:
    """Un contacto de la libreta y su acción, minimizado antes de guardarlo (F7-13d5, D-COEX-03):
    solo el teléfono y el usuario; nombres y alias nunca llegan a la base ni a un registro. El
    BSUID va resumido con clave (HMAC, F7-13d4) en la clave: es un dato personal y la clave sale en
    el listado de la ingesta (ADR-032 §10)."""
    person, meta, action = row.get("contact"), row.get("metadata"), row.get("action")
    user = person.get("user_id") if isinstance(person, dict) else None
    when = meta.get("timestamp") if isinstance(meta, dict) else None
    if row.get("type") != "contact" or action not in ("add", "remove"):
        raise Invalid("contact")
    if not isinstance(user, str) or not user or not re.fullmatch(r"[0-9]{1,12}", str(when)):
        raise Invalid("contact")
    who = sealed.digest("ingress.wa_contact", user.encode("utf-8", "surrogatepass"))
    key = f"wa:contact:{number}:{who}:{action}:{when}"  # por número (ADR-040)
    assert isinstance(person, dict)  # noqa: S101 — con `user_id` de texto, es un objeto
    kept = {k: person[k] for k in ("phone_number", "user_id") if k in person}
    row = {"type": "contact", "action": action, "metadata": {"timestamp": when}, "contact": kept}
    return Item("contact_sync", key, waba, number, row)


def _coexistence(
    field: str, waba: str, number: str, value: dict[str, Any], rejected: list[str], at: Any
) -> list[Item]:
    """Los ítems de un campo de la coexistencia (ADR-032 §3): uno por eco, por trozo de historial
    y por contacto y acción. Un ítem que no vale se descarta solo."""
    name, build = {"smb_message_echoes": ("message_echoes", _echo), "history": ("history", _chunk),
                   "smb_app_state_sync": ("state_sync", _contact)}[field]  # fmt: skip
    rows = value.get(name)
    if not isinstance(rows, list):  # también el contenido de un medio del historial (D-COEX-10)
        raise Invalid(name)
    if len(rows) > MAX_ROWS:
        raise Overflow(name)
    items: list[Item] = []
    for row in rows:
        try:
            if not isinstance(row, dict):
                raise Invalid(name)
            items.append(build(waba, number, row, at))
        except Invalid as error:
            rejected.append(error.reason)
    return items


def _change(waba: str, change: Any, rejected: list[str], at: Any = None) -> list[Item]:
    """Los ítems de un cambio. Un ítem que no vale se descarta solo (`rejected`): un cliente no
    puede envenenar el lote de otros. Lo que invalida el cambio entero lanza `Invalid`."""
    field, value = (
        (change.get("field"), change.get("value")) if isinstance(change, dict) else (0, 0)
    )
    if not isinstance(field, str) or not FIELD.fullmatch(field) or not isinstance(value, dict):
        raise Invalid("change")
    if field not in ("messages", *COEXISTENCE):  # plantillas…: F7-10 y F7-11; WABA y sin número
        digest = hashlib.sha256(json.dumps(change, sort_keys=True).encode()).hexdigest()
        if field == "account_update" and value.get("event") in ACCOUNT_EVENTS:
            parent = _parent(waba, value)  # el WABA y la hora en la clave: sin ellos, el mismo
            key = f"wa:{field}:{parent}:{_at(at)}:{digest[:32]}"  # evento de otro WABA se perdía
            return [Item("account", key, parent, None, change)]
        keyed = sealed.digest("ingress.wa_other", json.dumps(change, sort_keys=True).encode())
        return [Item("other", f"wa:{field}:{keyed}", waba, None, change)]  # F7-13d4
    metadata = value.get("metadata")
    number = metadata.get("phone_number_id") if isinstance(metadata, dict) else None
    if not isinstance(number, str) or not ID.fullmatch(number):
        raise Invalid("phone_number_id")
    if field in COEXISTENCE:
        return _coexistence(field, waba, number, value, rejected, at)
    items: list[Item] = []
    names = _profiles(value.get("contacts"))
    for name, build in (("messages", _message), ("statuses", _status)):
        rows = value.get(name, [])
        if not isinstance(rows, list):
            raise Invalid(name)
        if len(rows) > MAX_ROWS:
            raise Overflow(name)
        for row in rows:
            try:
                if not isinstance(row, dict):
                    raise Invalid(name)
                item = build(waba, number, row)
                if item.kind == "message":
                    _sender(item.payload, value.get("contacts"), names)
                items.append(item)
            except Invalid as error:
                rejected.append(error.reason)
    return items


def _no_story_media(message: dict[str, Any]) -> None:
    """Quita la URL de una mención o una respuesta a una historia: «You must not store or cache the
    media content» [S13]; no llega ni a la ingesta (ni a un ítem `FAILED` o `DEAD`)."""
    found = message.get("attachments")
    for attachment in found if isinstance(found, list) else []:
        if not isinstance(attachment, dict) or attachment.get("type") != "story_mention":
            continue
        if isinstance(payload := attachment.get("payload"), dict):
            payload.pop("url", None)
    reply = message.get("reply_to")
    if isinstance(reply, dict) and isinstance(reply.get("story"), dict):
        reply["story"].pop("url", None)


def _social(social: tuple[str, str], account: str, event: Any, field: str) -> Item:
    """Un evento de Instagram o Messenger. `sender` y `recipient` con ids de Meta; el cruce con la
    cuenta lo hace la ruta (`ACCOUNT_MISMATCH`), con la cuenta ya resuelta."""
    if not isinstance(event, dict):
        raise Invalid("event")
    people = (event.get("sender"), event.get("recipient"))
    ids = [p.get("id") if isinstance(p, dict) else None for p in people]
    if not all(isinstance(i, str) and PERSON.fullmatch(i) for i in ids):
        raise Invalid("ids")
    (platform, prefix), payload = social, event
    payload["standby"] = field == "standby"
    here = _quote(account, ID_MAX)  # la cuenta va en la clave: el mismo `mid` llega a dos cuentas
    message, read, delivered = event.get("message"), event.get("read"), event.get("delivery")
    if isinstance(message, dict):
        text = message.get("text")
        if text is not None and (not isinstance(text, str) or not 1 <= len(text) <= TEXT_MAX):
            raise Invalid("text")
        _no_story_media(message)
        tag = "del" if message.get("is_deleted") is True else "msg"
        key, kind = f"{prefix}:{tag}:{here}:{_quote(_mid(message.get('mid')), ID_MAX)}", "message"
    elif prefix == "ig" and isinstance(read, dict):
        key, kind = f"ig:read:{here}:{_quote(read.get('mid'), ID_MAX)}", "status"
    elif prefix == "fb" and isinstance(found := delivered or read, dict):
        mark = found.get("watermark")
        if not isinstance(mark, int) or isinstance(mark, bool) or not 1 <= mark < WATERMARK_MAX:
            raise Invalid("watermark")
        which = "delivery" if isinstance(delivered, dict) else "read"
        key, kind = f"fb:{which}:{here}:{ids[0]}:{mark}", "status"
    else:  # reacción, edición, postback…: se guarda y se ignora con su motivo
        keyed = sealed.digest("ingress.social_other", json.dumps(event, sort_keys=True).encode())
        key, kind = f"{prefix}:other:{here}:{KEYED}{keyed}", "other"  # F7b-04e: con clave
    return Item(kind, key, None, None, payload, platform, account)


def _social_entry(social: tuple[str, str], entry: Any, rejected: list[str]) -> list[Item]:
    account = entry.get("id") if isinstance(entry, dict) else None
    if not isinstance(account, str) or not ID.fullmatch(account):
        raise Invalid("account")  # nunca llega al resolver, que lanza con un id que no es de Meta
    fields = [f for f in ("messaging", "standby") if f in entry]
    if not fields or any(not isinstance(entry[f], list) for f in fields):
        raise Invalid("messaging")
    items: list[Item] = []
    for field in fields:
        if len(entry[field]) > MAX_ROWS:
            raise Overflow(field)
        for event in entry[field]:
            try:
                items.append(_social(social, account, event, field))
            except Invalid as error:
                rejected.append(error.reason)
    return items


@dataclass(frozen=True, slots=True)
class Parsed:
    items: list[Item]
    rejected: list[str]  # el motivo (corto y fijo) de cada ítem, cambio o entrada descartados


def parse(body: bytes) -> Parsed:
    """Valida el cuerpo (ya firmado) y lo divide en ítems. `Invalid` si no es lo que Meta envía:
    ni JSON, ni el objeto, ni la lista de entradas. `Overflow` si alguna lista o el total pasa de
    `MAX_ITEMS`. Dentro de eso, lo que no vale se descarta por ítem, por cambio o por entrada, y el
    resto sigue. No guarda nada."""
    try:
        event = json.loads(body, parse_constant=_no_constant)
    except ValueError, RecursionError:  # incluye UnicodeDecodeError; 100 000 corchetes
        raise Invalid("json") from None
    if not isinstance(event, dict) or _deep(event):
        raise Invalid("object")
    social = SOCIAL.get(event["object"]) if isinstance(event.get("object"), str) else None
    if social is None and event.get("object") != OBJECT:
        raise Invalid("object")
    entries = event.get("entry")
    if not isinstance(entries, list) or not entries:
        raise Invalid("entry")
    if len(entries) > MAX_ENTRIES:
        raise Overflow("entry")
    items: list[Item] = []
    rejected: list[str] = []
    for entry in entries:
        try:
            if social is not None:
                items += _social_entry(social, entry, rejected)
                continue
            waba = entry.get("id") if isinstance(entry, dict) else None
            changes = entry.get("changes") if isinstance(entry, dict) else None
            if not isinstance(waba, str) or not ID.fullmatch(waba):
                raise Invalid("waba")
            if not isinstance(changes, list) or not changes:
                raise Invalid("changes")
            if len(changes) > MAX_CHANGES:
                raise Overflow("changes")
            for change in changes:
                try:
                    items += _change(waba, change, rejected, entry.get("time"))
                except Invalid as error:
                    rejected.append(error.reason)
        except Invalid as error:
            rejected.append(error.reason)
    if len(items) > MAX_ITEMS:
        raise Overflow("items")
    return Parsed(items, rejected)


def signed(header: str | None, body: bytes) -> bool:
    """¿La firma de Meta es la del cuerpo crudo con alguno de los secretos? El mismo trabajo se
    envíe lo que se envíe: una cabecera mal formada se compara contra ceros, y se recorren todos
    los secretos."""
    found = SIGNATURE.fullmatch(header or "")
    supplied = (found.group(1).lower() if found else "0" * 64).encode()
    valid = False
    for secret in settings.META_APP_SECRETS:
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest().encode()
        valid |= hmac.compare_digest(expected, supplied)
    return valid and found is not None


def _subscribe(request: HttpRequest) -> HttpResponse:
    token = request.GET.get("hub.verify_token", "").encode()
    matches = hmac.compare_digest(token, settings.META_WEBHOOK_VERIFY_TOKEN.encode())
    challenge = request.GET.get("hub.challenge", "")
    if matches and request.GET.get("hub.mode") == "subscribe" and CHALLENGE.fullmatch(challenge):
        return HttpResponse(challenge, content_type="text/plain")
    return HttpResponse(status=403)


def _receive(request: HttpRequest) -> HttpResponse:
    length = request.META.get("CONTENT_LENGTH", "")
    declared = length.isascii() and length.isdigit() and int(length) > BODY_MAX
    # Si `Content-Length` ya lo supera, no se pide nada más. Con ASGI el servidor ya recibió el
    # cuerpo entero antes de la vista: el tope que de verdad protege la memoria es el del proxy.
    body = b"" if declared else request.read(BODY_MAX + 1)
    if declared or len(body) > BODY_MAX:
        logger.warning("meta.webhook.too_large")  # Meta reintenta; sin firma, nada más que el aviso
        return HttpResponse(status=413)
    if not signed(request.headers.get("X-Hub-Signature-256"), body):
        ingest_alerts.bad_signature()  # F7-11a: solo el conteo, sin dirección ni cuerpo
        return HttpResponse(status=401)
    try:
        parsed = parse(body)
    except Invalid as error:
        logger.warning("meta.webhook.invalid", reason=error.reason)
        return HttpResponse(status=200)  # firmado pero mal formado: 200, contado y sin procesar
    except Overflow as error:  # una cuenta absurda: nada a medias, y Meta reintenta
        logger.error("meta.webhook.over_cap", reason=error.reason)
        return HttpResponse(status=503)
    if parsed.rejected:
        logger.warning("meta.webhook.rejected", reasons=sorted(set(parsed.rejected)),
                       count=len(parsed.rejected))  # fmt: skip
    try:
        new = ingress.store(parsed.items)
    except DatabaseError as error:  # sin guardar no hay nada que procesar: 503 y Meta reintenta
        state = getattr(error.__cause__, "sqlstate", None)  # solo el código, nunca el mensaje
        logger.error("meta.webhook.store_failed", items=len(parsed.items), sqlstate=state)
        ingest_alerts.store_failed(state, len(parsed.items))  # F7b-04f: un id rechazado avisa
        return HttpResponse(status=503)
    if new:
        ingress.wake()
    logger.info("meta.webhook.received", items=len(parsed.items), new=new)
    return HttpResponse(status=200)


@csrf_exempt
def webhook(request: HttpRequest) -> HttpResponse:
    if not settings.META_ENABLED:
        raise Http404  # igual que una ruta que no existe
    if request.method == "GET":
        return _subscribe(request)
    if request.method == "POST":
        return _receive(request)
    return HttpResponseNotAllowed(["GET", "POST"])
