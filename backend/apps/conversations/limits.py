"""Lo que cada canal acepta en una respuesta (ADR-035 §7; F7b-16; ADR-054 §4): una sola tabla para
el adaptador (al despachar), el comando que encola (`record_outbound`, antes de crear la fila), la
ruta de medios y el compositor (`ChannelRefSerializer`). Pura.

Instagram: «Message text must be UTF-8 and be a 1000 bytes or less» (Messaging API, [S8] de
ADR-035); Messenger: 2000 caracteres (SIN VERIFICAR 6 de ADR-035). El resto de canales, el tope de
la API (`BODY_MAX`).

Medios salientes (MEDIA-07): por tipo, el tope del canal **y** el común de `outbound_media.CAPS`
(el menor; el propietario aún no decidió otro). Instagram: imagen png/jpeg 8 MB y archivo pdf
25 MB ([M7] de ADR-054); Messenger, por la Attachment Upload API: «8 MB for images and 25 MB for
all other file types» ([M5]), y como archivo solo PDF. Un canal sin fila acepta lo de `CAPS`
(WhatsApp, Sandbox); uno con la fila vacía, ningún medio (409). Meta no admite pie de foto en un
adjunto de Messenger ni de Instagram: ahí un medio con texto se rechaza (400) antes de guardar.

C6 de ADR-054: los medios de Instagram y Messenger solo salen con `META_MEDIA_SEND_ENABLED` (solo
`True` cuenta). Apagado, su tabla está vacía: la ruta da su 409 antes de leer el cuerpo, el
comando y el adaptador lo rechazan y el compositor no muestra el clip (`accepts_media`).
"""

from django.conf import settings

from apps.conversations import outbound_media
from apps.conversations.models import BODY_MAX

CHARACTERS, BYTES = "CHARACTERS", "BYTES"  # puntos de código o bytes UTF-8
TEXT_LIMITS = {"MESSENGER": (CHARACTERS, 2000), "INSTAGRAM": (BYTES, 1000)}
MEDIA_CAPS = {  # bytes por tipo: el tope de Meta; vale el menor con `CAPS`
    "INSTAGRAM": {"IMAGE": 8 << 20, "DOCUMENT": 25 << 20},
    "MESSENGER": {"IMAGE": 8 << 20, "DOCUMENT": 25 << 20},
}
NO_CAPTION = frozenset(MEDIA_CAPS)


def text_limit(platform: str) -> tuple[str, int]:
    return TEXT_LIMITS.get(platform, (CHARACTERS, BODY_MAX))


def fits(platform: str, text: str) -> bool:
    """¿Cabe el texto en el canal? Messenger cuenta caracteres; Instagram, bytes UTF-8."""
    unit, limit = text_limit(platform)
    return (len(text.encode()) if unit == BYTES else len(text)) <= limit


def media_caps(platform: str) -> dict[str, int]:
    """Los tipos (`IMAGE`, `DOCUMENT`) que acepta el canal, cada uno con el menor de los topes."""
    common = outbound_media.CAPS  # leído en cada llamada: un solo tope común
    if platform in MEDIA_CAPS and settings.META_MEDIA_SEND_ENABLED is not True:  # C6
        return {}
    own = MEDIA_CAPS.get(platform, common)
    return {kind: min(cap, common[kind]) for kind, cap in own.items() if kind in common}


def takes_media(platform: str) -> bool:
    return bool(media_caps(platform))


def takes_caption(platform: str) -> bool:
    return platform not in NO_CAPTION
