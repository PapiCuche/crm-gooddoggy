"""Lectura de entorno validada al arrancar (12-factor).

Sin dependencias externas: si falta un valor crítico, el proceso no arranca
(`ImproperlyConfigured`) en lugar de usar un valor por defecto inseguro.
"""

import base64
import os
import re
from typing import Any
from urllib.parse import unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}
# Esquema, host (un nombre en ASCII o una IPv6 entre corchetes) y puerto. Nada más: un espacio,
# una barra invertida o un carácter de control los lee cada navegador a su manera.
_ORIGIN = re.compile(
    r"https?://([A-Za-z0-9][A-Za-z0-9._-]{0,252}|\[[0-9A-Fa-f:.]+\])(:[0-9]{1,5})?"
)
# `versión:clave`. 43 caracteres de base64 para URL son 32 bytes; el relleno `=` es opcional.
_KEY = re.compile(r"([1-9][0-9]{0,4}):([A-Za-z0-9_-]{43})=?")
# ADR-041 y F12-01: variables que solo aceptan los settings `local`, y la forma de un simulador.
LOCAL_ONLY = ("META_GRAPH_SIMULATOR_URL", "GMAIL_SIMULATOR_URL")
_SIMULATOR = re.compile(r"http://[a-z0-9][a-z0-9.-]{0,252}:([1-9][0-9]{0,4})")


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"Falta la variable de entorno obligatoria {name}")
    return value


def optional(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


_META_SECRET = re.compile(r"[A-Za-z0-9]{16,128}")
_META_VERIFY = re.compile(r"[\x21-\x7e]{16,128}")
_META_VERSION = re.compile(r"v[0-9]{1,3}\.[0-9]{1,2}")


def boolean(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ImproperlyConfigured(f"{name} debe ser booleano, no {raw!r}")


def integer(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip()
    if not (value.isascii() and value.isdigit() and len(value) < 10):
        raise ImproperlyConfigured(f"{name} debe ser un entero no negativo, no {raw!r}")
    return int(value)


def keys(name: str) -> dict[int, bytes]:
    """Claves de 256 bits con su versión (`1:<clave>,2:<clave>`; cada clave, 32 bytes en
    base64 para URL), o vacío si no se da. Las versiones van de 1 a 65535 y no se repiten;
    tampoco una clave. El error solo nombra la variable: su valor es un secreto."""
    value = os.environ.get(name, "").strip()
    found: dict[int, bytes] = {}
    for item in value.split(",") if value else []:
        match = _KEY.fullmatch(item.strip())
        version = int(match[1]) if match else 0
        key = base64.urlsafe_b64decode(match[2] + "=") if match else b""
        if not 0 < version < 2**16 or version in found or key in found.values() or len(key) != 32:
            raise ImproperlyConfigured(
                f"{name} debe ser una lista de `versión:clave`, con claves de 32 bytes en base64"
            )
        found[version] = key
    return found


def origin(name: str) -> str:
    """Un origen web (`https://app.example.com`, con puerto si lo lleva), o vacío si no se da.
    Sin ruta, consulta, fragmento ni credenciales: con él se componen enlaces."""
    value = os.environ.get(name, "").strip()
    if not value:
        return ""
    try:
        valid = bool(_ORIGIN.fullmatch(value)) and urlsplit(value).port != 0
    except ValueError:  # un puerto fuera de rango, o una dirección entre corchetes que no es IPv6
        valid = False
    if not valid:  # solo se nombra la variable: el valor puede llevar credenciales
        raise ImproperlyConfigured(f"{name} debe ser un origen http(s) sin ruta ni credenciales")
    return value


def refuse_local_only() -> None:
    """ADR-041: production, migrate y test no arrancan con una variable de `LOCAL_ONLY`, aunque
    venga vacía. Solo se nombra la variable."""
    found = [name for name in LOCAL_ONLY if name in os.environ]
    if found:
        raise ImproperlyConfigured("Variables solo del stack local: " + ", ".join(found))


def simulator(name: str) -> str:
    """ADR-041: el origen del simulador local, `http://<host>:<puerto>` en minúsculas y sin ruta,
    consulta ni credenciales; o vacío."""
    value = os.environ.get(name, "").strip()
    found = _SIMULATOR.fullmatch(value)
    if value and not (found and int(found.group(1)) <= 65535):
        raise ImproperlyConfigured(f"{name} debe ser http://<host>:<puerto>, sin ruta")
    return value


def csv_list(name: str) -> list[str]:
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]


def cdn_hosts(name: str, families: tuple[str, ...], token_hosts: list[str]) -> tuple[str, ...]:
    """MEDIA-04a (ADR-054 §3, D-MEDIA-10): las entradas de la CDN de Meta, un subconjunto exacto
    de `families` (sin comodines ni mayúsculas) que no cubre ningún host al que va un token
    (`token_hosts`: la allowlist y `META_MEDIA_HOSTS`). Vacía: apagado (C6)."""
    found = tuple(csv_list(name))
    if not set(found) <= set(families):
        raise ImproperlyConfigured(f"{name}: solo entradas de {', '.join(families)}")
    for host in token_hosts:
        host = host.lower()
        if any(host == e[1:] or host.endswith(e) for e in found):
            raise ImproperlyConfigured(f"{name} no puede cubrir un host con token")
    return found


CONNECT_TIMEOUT = 3  # segundos para abrir una conexión con PostgreSQL


def database(url: str, *, asgi: bool = False) -> dict[str, Any]:
    """Convierte postgres://user:pass@host:port/name en la configuración de Django.

    F1-DB-01 (#1134): el proceso ASGI (`config/asgi.py`: backend y ws) no conserva conexiones.
    Django atiende cada petición ASGI en un hilo propio y, con `CONN_MAX_AGE`, deja la conexión
    de ese hilo abierta e inactiva al acabar: se acumulan hasta agotar `max_connections`. Con 0,
    la cierra al terminar cada petición. Los workers de Celery y los comandos (un hilo que se
    reutiliza) siguen conservándola 60 s.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql") or not parts.path.lstrip("/"):
        raise ImproperlyConfigured(
            "DATABASE_URL debe tener la forma postgres://user:pass@host:port/db"
        )
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parts.path.lstrip("/")),
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": parts.hostname or "",
        "PORT": str(parts.port or ""),
        "CONN_MAX_AGE": 0 if asgi else 60,
        "CONN_HEALTH_CHECKS": True,
        # F1-14: un host que no contesta falla en segundos (readiness, web y workers), no cuelga.
        "OPTIONS": {"connect_timeout": CONNECT_TIMEOUT},
    }


def check_meta(
    secrets: list[str],
    verify_token: str,
    version: str,
    throttle: tuple[int, int],
    send_limit: tuple[int, int],
    broker: str,
    coex_limit: tuple[int, int],
) -> None:
    """Valida los ajustes del canal de WhatsApp (ADR-029) con el canal encendido. Los errores solo
    nombran la variable: los valores son secretos."""
    if not 1 <= len(secrets) <= 3 or len(set(secrets)) != len(secrets):
        raise ImproperlyConfigured(
            "META_APP_SECRETS: de 1 a 3 secretos distintos, el vigente primero"
        )
    if any(not _META_SECRET.fullmatch(item) for item in secrets):
        raise ImproperlyConfigured("META_APP_SECRETS: cada secreto, de 16 a 128 letras o dígitos")
    if not _META_VERIFY.fullmatch(verify_token) or verify_token in secrets:
        raise ImproperlyConfigured(
            "META_WEBHOOK_VERIFY_TOKEN: de 16 a 128 caracteres sin espacios, distinto de un secreto"
        )
    if not _META_VERSION.fullmatch(version):
        raise ImproperlyConfigured("META_GRAPH_VERSION debe tener la forma vNN.N")
    # El tope de las rutas de la cuenta (F7-02e): sin él un administrador agotaría el límite de
    # la app de Meta, una sola por despliegue. Ventana menor que la calma de la purga del acceso.
    limit, window = throttle
    if not (1 <= limit <= 60 and 60 <= window <= 840):
        raise ImproperlyConfigured(
            "CHANNEL_CHECK_THROTTLE: 1 a 60 peticiones, ventana de 60 a 840 s"
        )
    # El limitador de envíos (F7-05c) cuenta en Redis: sin broker o sin tope válido, no arranca.
    if not 1 <= send_limit[0] <= 60 or not 1 <= send_limit[1] <= 60 or not broker:
        raise ImproperlyConfigured(
            "CHANNEL_SEND_LIMIT (1 a 60 envíos, ventana de 1 a 60 s) y CELERY_BROKER_URL"
        )
    # F7-13d5 (ADR-032 §9): la coexistencia tiene un rendimiento fijo de 20 por segundo; su tope,
    # por debajo, con ventana de 1 s. Es fija: en el borde de dos ventanas salen hasta el doble del
    # tope (10 con el 5 del código; 19 dejaría 38), así que el margen lo da el valor del código.
    if not (1 <= coex_limit[0] < 20 and coex_limit[1] == 1):
        raise ImproperlyConfigured("CHANNEL_COEX_SEND_LIMIT: de 1 a 19 envíos por ventana de 1 s")


def check_ai_throttle(throttle: tuple[int, int]) -> None:
    """El tope de escrituras de las rutas de cuentas del proveedor de IA (F8-03d, F8-03e): sin él,
    la prueba de conexión se repetiría en bucle contra el proveedor. Ventana menor que la calma de
    la purga del acceso."""
    limit, window = throttle
    if not (1 <= limit <= 60 and 60 <= window <= 840):
        raise ImproperlyConfigured("AI_ACCOUNT_THROTTLE: 1 a 60 peticiones, ventana de 60 a 840 s")


def check_ai_copilot_throttle(throttle: tuple[int, int]) -> None:
    """El tope por persona de las sugerencias del copiloto (F8-08h): sin él, una persona gastaría
    el presupuesto de todos. Ventana menor que la calma de la purga del acceso."""
    limit, window = throttle
    if not (1 <= limit <= 60 and 60 <= window <= 840):
        raise ImproperlyConfigured("AI_COPILOT_THROTTLE: 1 a 60 peticiones, ventana de 60 a 840 s")


def check_ai_copilot_org_throttle(throttle: tuple[int, int], person: tuple[int, int]) -> None:
    """El tope por organización del copiloto (F8-08m): sin él, una organización agotaría el
    servidor y el proveedor; nunca por debajo del de una persona, y su ventana, menor que la calma
    de la purga del acceso."""
    limit, window = throttle
    if not (person[0] <= limit <= 600 and 60 <= window <= 840):
        raise ImproperlyConfigured(
            "AI_COPILOT_ORG_THROTTLE: del tope por persona a 600 peticiones, ventana de 60 a 840 s"
        )


def check_ai_exclusion_throttle(throttle: object) -> None:
    """El tope por persona de excluir conversaciones de la IA (F8-13c, F8-13e): cada `PUT` puede
    esperar a una llamada en curso con una conexión tomada. Dos enteros (ni booleanos ni
    decimales); ventana menor que la calma de la purga del acceso."""
    if not (
        isinstance(throttle, tuple)
        and len(throttle) == 2
        and all(type(value) is int for value in throttle)
        and 1 <= throttle[0] <= 60
        and 60 <= throttle[1] <= 840
    ):
        raise ImproperlyConfigured(
            "AI_EXCLUSION_THROTTLE: 1 a 60 peticiones, ventana de 60 a 840 s"
        )


def check_ai_send_check_seconds(seconds: object) -> None:
    """El plazo de la comprobación de justo antes de cada envío a la IA (F8-13e): un número de 0,1
    a 10 s; con menos no cabe la comprobación y con más retiene la conexión al proveedor."""
    if (
        isinstance(seconds, bool)
        or not isinstance(seconds, int | float)
        or not (0.1 <= seconds <= 10)
    ):
        raise ImproperlyConfigured("AI_SEND_CHECK_SECONDS: un número de 0,1 a 10 segundos")


def check_floor_throttle(rules: dict[str, tuple[int, int]]) -> None:
    """El tope de las rutas que miden el suelo de costo (F5-09e2): sin él, el costo se deduce."""
    quote, user = rules["quote"], rules["user"]
    if not (1 <= quote[0] <= user[0] <= 100 and 60 <= quote[1] <= user[1] <= 7 * 24 * 60 * 60):
        raise ImproperlyConfigured(
            "QUOTE_FLOOR_THROTTLE: 1 a 100 peticiones y ventanas de 60 s a 7 días, la de la "
            "cotización dentro de la de la persona"
        )
