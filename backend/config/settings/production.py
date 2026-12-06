"""Producción. Sin valores por defecto inseguros: falla al arrancar si falta algo crítico."""

import ipaddress
import os
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured
from django.http.request import validate_host

from config import env
from config.settings.base import *  # noqa: F403
from config.settings.base import (
    AI_ACCOUNT_THROTTLE,
    AI_COPILOT_ORG_THROTTLE,
    AI_COPILOT_THROTTLE,
    AI_EXCLUSION_THROTTLE,
    AI_SEND_CHECK_SECONDS,
    ALLOWED_HOSTS,
    APP_ORIGIN,
    CELERY_BROKER_URL,
    CHANNEL_CHECK_THROTTLE,
    CHANNEL_COEX_SEND_LIMIT,
    CHANNEL_SEND_LIMIT,
    DEFAULT_FROM_EMAIL,
    EMAIL_HOST,
    EMAIL_HOST_PASSWORD,
    EMAIL_HOST_USER,
    EMAIL_USE_SSL,
    EMAIL_USE_TLS,
    MAIL_BACKEND,
    META_APP_SECRETS,
    META_ENABLED,
    META_GRAPH_VERSION,
    META_WEBHOOK_VERIFY_TOKEN,
    QUOTE_FLOOR_THROTTLE,
    SANDBOX_INBOUND_ENABLED,
    SECRET_KEY,
    SECRETS_KEKS,
    STORAGE_PUBLIC_ENDPOINT_URL,
    TEST_ACCOUNTS_ORGANIZATION,
)

# ADR-002 §1.1: la credencial del migrador (BYPASSRLS) es exclusiva del job de migraciones.
# web/worker/ws/beat se niegan a arrancar si la reciben. Solo se nombra la variable, nunca su valor.
FORBIDDEN_RUNTIME_VARIABLES = ("DATABASE_MIGRATOR_URL", "CRM_MIGRATOR_PASSWORD")
env.refuse_local_only()  # ADR-041: el simulador local de Graph nunca en production
_leaked = [name for name in FORBIDDEN_RUNTIME_VARIABLES if name in os.environ]
if _leaked:
    raise ImproperlyConfigured(
        "El runtime recibió credenciales de migración prohibidas: " + ", ".join(_leaked)
    )

DEBUG = False
ENFORCE_RUNTIME_DB_ROLE = True  # ADR-002 §1.1: ni superusuario, ni BYPASSRLS, ni propietario
if env.boolean("DJANGO_DEBUG", False):
    raise ImproperlyConfigured("DEBUG no puede activarse en production")
if TEST_ACCOUNTS_ORGANIZATION:  # ADR-026 §1: nunca hay accesos de prueba en production
    raise ImproperlyConfigured("DJANGO_TEST_ACCOUNTS_ORGANIZATION no puede activarse en production")
if SANDBOX_INBOUND_ENABLED:  # F1-14: inyectaría mensajes de clientes falsos
    raise ImproperlyConfigured("SANDBOX_INBOUND_ENABLED no puede activarse en production")
if not ALLOWED_HOSTS:
    raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS es obligatorio en production")
if SECRET_KEY.startswith("django-insecure") or len(SECRET_KEY) < 50:
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY de production debe ser aleatoria y de 50+ caracteres"
    )

# ADR-008: storage con TLS. Vacío = AWS por defecto; explícito = https y sin credenciales.
_storage = urlsplit(env.optional("STORAGE_ENDPOINT_URL", ""))
if _storage.geturl() and (_storage.scheme != "https" or _storage.username or _storage.password):
    raise ImproperlyConfigured(
        "STORAGE_ENDPOINT_URL de production debe ser https y sin credenciales"
    )
# Las URLs firmadas que abre el navegador: https y en otro **host** que la aplicación (las cookies
# no distinguen puertos: con el mismo host, el almacén recibiría la cookie de sesión). Se compara el
# host, sin puerto, sin punto final y sin mayúsculas, con el de `APP_ORIGIN` y con `ALLOWED_HOSTS`
# por las reglas de Django (`.example.com` y `*` incluidos: con `*` no se acepta ninguno). Vacío,
# se firma con `STORAGE_ENDPOINT_URL`, así que se comprueba ese. `env.origin` ya rechaza
# credenciales y rutas.
_signing = urlsplit(STORAGE_PUBLIC_ENDPOINT_URL or _storage.geturl())
_signing_host = (_signing.hostname or "").rstrip(".").lower()
_app_host = (urlsplit(APP_ORIGIN).hostname or "").rstrip(".").lower()
if _signing.geturl() and (
    _signing.scheme != "https"
    or _signing_host == _app_host
    or validate_host(_signing_host, ALLOWED_HOSTS)
):
    raise ImproperlyConfigured(
        "El almacén que firma para el navegador (STORAGE_PUBLIC_ENDPOINT_URL o, vacío,"
        " STORAGE_ENDPOINT_URL) debe ser https y de otro host que la app"
    )

# ADR-019: sin servidor de correo, enviar falla al intentarlo. Con servidor, va cifrado
# (STARTTLS o TLS implícito, no los dos), con remitente y con credenciales.
if EMAIL_HOST and not (
    EMAIL_USE_TLS != EMAIL_USE_SSL
    and DEFAULT_FROM_EMAIL
    and EMAIL_HOST_USER
    and EMAIL_HOST_PASSWORD
):
    raise ImproperlyConfigured(
        "El correo de production (EMAIL_HOST) exige EMAIL_USE_TLS o EMAIL_USE_SSL (uno de los"
        " dos), MAIL_FROM, EMAIL_HOST_USER y EMAIL_HOST_PASSWORD"
    )
# ADR-021 §8: un enlace que cambia una contraseña no viaja por http.
if EMAIL_HOST and not APP_ORIGIN.startswith("https://"):
    raise ImproperlyConfigured("Con correo configurado, APP_ORIGIN de production debe ser https")
if MAIL_BACKEND != "smtp":
    raise ImproperlyConfigured("MAIL_BACKEND de production debe ser smtp")
# ADR-022 §6: desde que una ruta guarda un secreto cifrado (el alta de TOTP, F2-97), sin claves
# no se arranca. Aquí nunca se deriva una de desarrollo.
if not SECRETS_KEKS:
    raise ImproperlyConfigured("SECRETS_KEKS es obligatorio en production (ADR-022 §6)")
# ADR-029: con el canal de WhatsApp encendido, sus ajustes son obligatorios y válidos. Apagado
# (el valor por omisión) no se exige nada.
# F7-13d (ADR-032 §1.6): solo la activación del propietario (F7-13k) cambia esta comprobación.
# Sin importarla por nombre: apagada no se configura (no va en la plantilla del entorno).
if META_COEXISTENCE_ENABLED or META_COEX_HISTORY_SYNC_ALLOWED:  # noqa: F405
    raise ImproperlyConfigured("La coexistencia de WhatsApp espera la activación (F7-13k)")
if META_ENABLED:
    env.check_meta(
        META_APP_SECRETS,
        META_WEBHOOK_VERIFY_TOKEN,
        META_GRAPH_VERSION,
        CHANNEL_CHECK_THROTTLE,
        CHANNEL_SEND_LIMIT,
        CELERY_BROKER_URL,
        CHANNEL_COEX_SEND_LIMIT,
    )

env.check_floor_throttle(QUOTE_FLOOR_THROTTLE)  # el tope del oráculo del costo (F5-09e2)
env.check_ai_throttle(AI_ACCOUNT_THROTTLE)  # el tope de la prueba de conexión de IA (F8-03d)
env.check_ai_copilot_throttle(AI_COPILOT_THROTTLE)  # el de las sugerencias (F8-08h)
env.check_ai_copilot_org_throttle(AI_COPILOT_ORG_THROTTLE, AI_COPILOT_THROTTLE)  # F8-08m
env.check_ai_exclusion_throttle(AI_EXCLUSION_THROTTLE)  # el de excluir (F8-13e)
env.check_ai_send_check_seconds(AI_SEND_CHECK_SECONDS)  # la comprobación de antes del envío

# Loopback para las sondas locales (HEALTHCHECK del contenedor): se añade DESPUÉS de validar,
# así una DJANGO_ALLOWED_HOSTS vacía sigue fallando y el operador no necesita conocer la sonda.
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")
ALLOWED_HOSTS = list(dict.fromkeys([*ALLOWED_HOSTS, *LOOPBACK_HOSTS]))

# La dirección del cliente (auditoría de plataforma, límite de intentos) es la que resuelve
# uvicorn, que solo acepta `X-Forwarded-For` de estas direcciones o redes. Sin declararlas,
# todos los clientes tendrían la del proxy; con `*` o una red que lo abarque todo, cada cliente
# elegiría la suya. uvicorn ignora en silencio lo que no es una IP o una red: aquí no arranca.
FORWARDED_ALLOW_IPS = env.csv_list("FORWARDED_ALLOW_IPS")
_WIDEST = {4: 8, 6: 16}  # prefijo mínimo: una red de proxies nunca es media Internet
_MAPPED = ipaddress.ip_network("::ffff:0:0/96")  # IPv4 escrita como IPv6: uvicorn no la casa


def _is_proxy(item: str) -> bool:
    try:
        network = ipaddress.ip_network(item)  # estricto, como uvicorn: `10.0.0.2/24` no vale
    except ValueError:
        return False
    mapped = network.version == 6 and network.overlaps(_MAPPED)
    return network.prefixlen >= _WIDEST[network.version] and not mapped


if not FORWARDED_ALLOW_IPS or not all(map(_is_proxy, FORWARDED_ALLOW_IPS)):
    raise ImproperlyConfigured(
        "FORWARDED_ALLOW_IPS es obligatorio en production: direcciones IP o redes CIDR de los"
        " proxies (10.0.3.2, 10.0.5.0/24), sin bits de host ni nombres, no más anchas que /8"
        " (IPv4) o /16 (IPv6); nunca *"
    )
if "UVICORN_FORWARDED_ALLOW_IPS" in os.environ:  # uvicorn la prefiere a la que se validó
    raise ImproperlyConfigured("UVICORN_FORWARDED_ALLOW_IPS no se admite: usar FORWARDED_ALLOW_IPS")

# Detrás del reverse proxy (ADR-003): el proxy termina TLS y envía X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_REDIRECT_EXEMPT = [r"^health/"]  # sondas internas del orquestador
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_NAME = "__Host-crm_session"  # solo válido con Secure, Path=/ y sin Domain
CSRF_COOKIE_SECURE = True
X_FRAME_OPTIONS = "DENY"
CSRF_TRUSTED_ORIGINS = env.csv_list("DJANGO_CSRF_TRUSTED_ORIGINS")
