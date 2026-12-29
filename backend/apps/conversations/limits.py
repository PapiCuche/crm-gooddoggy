"""Lo que cada canal acepta en una respuesta (ADR-035 §7; F7b-16): una sola tabla para el
adaptador de Meta (`meta_page`, al despachar), el comando que encola (`record_outbound`, antes de
crear la fila), la ruta de medios y el compositor (`ChannelRefSerializer`).

Instagram: «Message text must be UTF-8 and be a 1000 bytes or less» (Messaging API, [S8] de
ADR-035); Messenger: 2000 caracteres (SIN VERIFICAR 6 de ADR-035). Medios (MEDIA-07): por tipo, el
menor entre el tope de Meta ([M5] [M7] de ADR-054) y el común `outbound_media.CAPS`; sin pie de
foto en Instagram ni Messenger (400). C6: ahí, solo con `META_MEDIA_SEND_ENABLED` (solo `True`
cuenta); apagado, la tabla está vacía (409, sin clip). El resto de canales: `BODY_MAX` y `CAPS`.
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
