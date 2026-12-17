"""Desarrollo local. Nunca se usa en producción."""

import hashlib
import os
from typing import Any

os.environ.setdefault("DJANGO_SECRET_KEY", "django-insecure-local-only-not-for-production")
os.environ.setdefault("DATABASE_URL", "postgres://crm_app:change-me-local-app@localhost:5432/crm")

from config import env  # noqa: E402
from config.settings.base import *  # noqa: E402,F403

DEBUG = True
# ADR-041: solo aquí. Con ella, `core.http` manda las llamadas a Graph al simulador del stack.
META_GRAPH_SIMULATOR_URL = env.simulator("META_GRAPH_SIMULATOR_URL")
# F12-01: Google, a su simulador; sus hosts entran en la allowlist solo aquí, nunca en production.
GMAIL_SIMULATOR_URL = env.simulator("GMAIL_SIMULATOR_URL")
if GMAIL_SIMULATOR_URL:
    HTTP_ALLOWED_HOSTS = [*HTTP_ALLOWED_HOSTS, GOOGLE_OAUTH_HOST, GMAIL_API_HOST]  # noqa: F405
SANDBOX_INBOUND_ENABLED = env.boolean("SANDBOX_INBOUND_ENABLED", True)  # F1-14
# Compose (F1-10): sondas internas por nombre de servicio (p. ej. `backend`).
ALLOWED_HOSTS = ["localhost", "127.0.0.1", *env.csv_list("DJANGO_ALLOWED_HOSTS")]
# Compose lo activa: el stack local también prueba que el runtime es crm_app (ADR-002 §1.1).
ENFORCE_RUNTIME_DB_ROLE = env.boolean("ENFORCE_RUNTIME_DB_ROLE", False)
# `next dev` hace de proxy de /api y cambia la cabecera Host: sin esto, la comprobación de
# Origin del CSRF rechazaría toda mutación hecha desde el navegador en desarrollo.
CSRF_TRUSTED_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    *env.csv_list("DJANGO_CSRF_TRUSTED_ORIGINS"),
]

# ADR-029: con el canal de WhatsApp encendido (contra el simulador), los mismos ajustes que en
# production; apagado, nada.
if META_ENABLED:  # noqa: F405
    _meta: list[Any] = [META_APP_SECRETS, META_WEBHOOK_VERIFY_TOKEN, META_GRAPH_VERSION]  # noqa: F405
    _meta += [CHANNEL_CHECK_THROTTLE, CHANNEL_SEND_LIMIT, CELERY_BROKER_URL]  # noqa: F405
    _meta.append(CHANNEL_COEX_SEND_LIMIT)  # noqa: F405 — F7-13d5
    env.check_meta(*_meta)

# Sin `SECRETS_KEKS`, una clave de desarrollo derivada de la SECRET_KEY local (ADR-022 §6): el
# cifrado de secretos funciona sin configurar nada. Nunca en production, que no hereda de aquí.
SECRETS_KEKS = env.keys("SECRETS_KEKS") or {
    1: hashlib.sha256(b"dev-kek:" + SECRET_KEY.encode()).digest()  # noqa: F405
}
