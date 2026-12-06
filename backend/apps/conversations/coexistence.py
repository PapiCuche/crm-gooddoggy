"""El alta de un número de WhatsApp en coexistencia con la app WhatsApp Business por Embedded Signup
(F7-13d; ADR-032 §2). Lo del navegador es dato no confiable; la organización sale del contexto.
`start` da un `state` firmado con la organización y la persona, con su `nonce` en la sesión del
servidor (`take_state` lo gasta siempre); `connect` cambia el código por el token **en el
servidor**, una sola vez, comprueba el número con Meta, suscribe la app al WABA y guarda la cuenta.
No registra el número; las sincronizaciones elegidas salen por el outbox (`syncs`, F7-13d2).
Desconectar es `accounts.disconnect`, sin llamar a
Meta: el desregistro está prohibido en coexistencia y quitar la suscripción del WABA no está
confirmado (SIN VERIFICAR 9 de ADR-032) y cortaría los demás números del WABA."""

import re
import secrets
from typing import Any

from django.conf import settings
from django.core import signing
from django.db import IntegrityError, connections, transaction

from apps.conversations import accounts, credentials, graph, syncs
from apps.conversations.accounts import NUMBER_REFUSED, BadNumber
from apps.conversations.models import COEX_WABA_OWNER, META_ID, ChannelAccount, Credential, Platform
from core.ids import new_id
from core.tenancy.context import TenantContext
from core.tenancy.scope import require_scope

STATE_SECONDS = 15 * 60  # como el segundo factor reciente que pide la ruta
STATE_SALT = "conversations.coexistence.signup"
NONCE = "coex_signup_nonce"  # la clave en la sesión del servidor
TAKEN = ("channel_accounts_external_uq", COEX_WABA_OWNER)


class StateRejected(Exception):  # noqa: N818 — un valor, no un fallo
    """El `state` del alta no vale (otra sesión, otra organización u otra persona, caducado o ya
    usado): el mismo error para todos, se vuelve a empezar."""


def enabled() -> None:
    """`graph.ChannelNotEnabled` si el alta no está encendida y configurada en este despliegue."""
    ids = (settings.META_APP_ID, settings.META_EMBEDDED_SIGNUP_CONFIG_ID)
    on = settings.META_ENABLED and settings.META_COEXISTENCE_ENABLED and settings.META_APP_SECRETS
    if not (on and all(re.fullmatch(META_ID, value) for value in ids)):
        raise graph.ChannelNotEnabled


def start(ctx: TenantContext, session: Any) -> dict[str, Any]:
    """Lo que el navegador necesita para abrir el alta: el id de la app, el de la configuración de
    Embedded Signup (ninguno es secreto) y un `state` nuevo, que sustituye al anterior."""
    require_scope(ctx)
    accounts._allowed(ctx)
    enabled()
    nonce = secrets.token_urlsafe(32)
    session[NONCE] = nonce
    payload = {"n": nonce, "o": str(ctx.organization_id), "u": str(ctx.user_id)}
    return {
        "app_id": settings.META_APP_ID,
        "config_id": settings.META_EMBEDDED_SIGNUP_CONFIG_ID,
        "state": signing.dumps(payload, salt=STATE_SALT),
        "expires_in": STATE_SECONDS,
    }


def take_state(ctx: TenantContext, session: Any, state: str) -> None:
    """Gasta el `state` del alta: el `nonce` sale de la sesión siempre, valga o no."""
    kept = session.pop(NONCE, None)
    try:
        found = signing.loads(state, salt=STATE_SALT, max_age=STATE_SECONDS)
        same = [found["o"], found["u"]] == [str(ctx.organization_id), str(ctx.user_id)]
        if not (same and isinstance(kept, str) and secrets.compare_digest(str(found["n"]), kept)):
            raise StateRejected
    except (signing.BadSignature, KeyError, TypeError) as error:
        raise StateRejected from error


def connect(
    ctx: TenantContext, *, name: str, code: str, waba_id: str, phone_number_id: str,
    sync_contacts: bool = False, sync_history: bool = False,
) -> tuple[ChannelAccount, Credential]:  # fmt: skip
    """ADR-032 §2, pasos 1 a 5 y 7. `BadNumber` (mal formado, ya registrado o su WABA en otra
    organización: el mismo error), `ValueError`, `graph.SignupLost`, `graph.GraphRejected`
    (`NotOnBusinessApp`), `graph.GraphUnavailable`, `graph.ChannelNotEnabled`, `AccessDenied`.
    Nada se guarda si algo falla; el token, solo cifrado. Las sincronizaciones elegidas se
    comprueban (`syncs.check`: su ajuste y, el historial, un Owner) antes de llamar a Meta."""
    alias = require_scope(ctx)
    number, waba = accounts._id(phone_number_id, "número"), accounts._id(waba_id, "WABA")
    accounts._name(name)
    accounts._allowed(ctx)
    enabled()
    syncs.check(ctx, contacts=sync_contacts, history=sync_history)
    token = graph.exchange_code(code)  # desde aquí el código ya no vale: cualquier fallo, de nuevo
    seen = graph.phone_number(token, waba, number)
    graph.business_app(token, number)
    graph.subscribe(token, waba, fields=None)  # suscribir otra vez no cambia nada en Meta
    account_id = new_id()
    try:
        with transaction.atomic(using=alias):
            # De una en una por WABA, como las páginas (F7b-06e): dos organizaciones que guardan a
            # la vez se esperarían en la `EXCLUDE` (un deadlock); así la segunda ve la primera.
            with connections[alias].cursor() as cursor:
                key = f"channel_waba:{waba}"
                cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [key])
            now = accounts._db_now(alias)
            credential = credentials.store(ctx, account_id, token)
            account = ChannelAccount.objects.using(alias).create(
                id=account_id, platform=Platform.WHATSAPP, name=name, external_account_id=number,
                external_parent_id=waba, display_identifier=seen["display"], status="PENDING",
                status_detail="WEBHOOK_NOT_SEEN", quality_rating=seen["quality_rating"],
                messaging_limit_tier=seen["messaging_limit_tier"], last_healthcheck_at=now,
                credential_id=credential.pk, created_by_user_id=ctx.user_id,
                connection_mode="COEXISTENCE", coexistence_onboarded_at=now,
            )  # fmt: skip
            accounts._announce(ctx, "channel_account.connected", account, None, str(credential.pk))
            syncs.enqueue(ctx, account.pk, contacts=sync_contacts, history=sync_history)
    except IntegrityError as error:
        if getattr(getattr(error.__cause__, "diag", None), "constraint_name", "") not in TAKEN:
            raise
        raise BadNumber(NUMBER_REFUSED) from None  # sin el nombre de la restricción ni el valor
    return account, credential
