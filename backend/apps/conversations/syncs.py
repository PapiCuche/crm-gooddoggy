"""Las dos sincronizaciones de una sola vez de la coexistencia (F7-13d2, #1322; ADR-032 §2.6, E2 de
D-COEX-02, D-COEX-03): la libreta (`contacts`) y el historial (`history`).

Se eligen en el alta (`coexistence.connect`, que comprueba `check` antes de llamar a Meta) y salen
por el outbox: `channel_account.sync_wanted` lleva el tipo y quién la pidió (solo ids). La tarea
(`request`), en el scope de la organización del evento, bloquea la cuenta, vuelve a mirar el
ajuste y al Owner, y pasa `NOT_REQUESTED` → `REQUESTED` (con quién y cuándo, la hora de la base)
**antes** de llamar; después, una sola llamada a `smb_app_data` sin reintentos. Cualquier fallo,
también una respuesta perdida, deja `REQUESTED` (Meta pudo hacerla: vale una vez) y se audita con
un código cerrado; nunca se repite. Pasadas 24 h desde el alta, `EXPIRED` sin llamar. Una petición
sin datos al cabo de `WAIT` se cierra (`EXPIRED`, `close_stale`): así deja de abrir la puerta de
los procesadores de #746 y #747. La base guarda las transiciones (migración `0082`); quién es Owner,
los ajustes, el plazo y la llamada única son de la aplicación. Ni el token ni nada personal llega a
registros, auditoría u outbox.
"""

import datetime as dt
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db.models import DateTimeField, ExpressionWrapper
from django.db.models.functions import Now

from apps.access.models import MembershipRole
from apps.access.selectors import AccessDenied, Denied
from apps.audit.services import Entity, record
from apps.conversations import credentials, graph
from apps.conversations.models import ChannelAccount, Credential
from core import sealed
from core.outbox import emit
from core.tenancy.context import TenantContext
from core.tenancy.scope import require_scope, tenant_scope

KINDS = ("contacts", "history")
SETTING = {
    "contacts": "META_COEX_CONTACTS_SYNC_ALLOWED",
    "history": "META_COEX_HISTORY_SYNC_ALLOWED",
}
WANTED = "channel_account.sync_wanted"
WINDOW = dt.timedelta(hours=24)  # Meta: cada una, dentro de las 24 h del alta [S1]
WAIT = dt.timedelta(days=7)  # lo que una petición espera sus datos antes de cerrarse
# El código cerrado de cada fallo de la llamada, en orden (`TokenRejected` es un `GraphRejected`).
FAILURES: tuple[tuple[type[Exception], str], ...] = (
    (graph.TokenRejected, "TOKEN_REJECTED"), (graph.GraphRejected, "REJECTED"),
    (graph.GraphUnavailable, "UNAVAILABLE"), (graph.ChannelNotEnabled, "DISABLED"),
    (sealed.SealError, "UNREADABLE"),
)  # fmt: skip


class SyncNotAllowed(AccessDenied):
    """Quien da el alta no puede pedir lo que eligió (su ajuste o, el historial, el rol Owner): un
    403 propio, para que la pantalla lo explique (F7-13e2). `channels.manage` va antes."""

    def __init__(self) -> None:
        super().__init__(Denied.PERMISSION)


def _may(ctx: TenantContext, kind: str, user_id: UUID | None) -> bool:
    """Su ajuste encendido y, el historial, un miembro activo con el rol Owner (E2; el rol, por su
    marca, nunca por el código): `channels.manage` solo no basta."""
    if not getattr(settings, SETTING[kind]):
        return False
    owners = MembershipRole.objects.using(require_scope(ctx)).filter(
        role__is_owner_role=True, membership__user_id=user_id, membership__status="ACTIVE",
        membership__user__is_active=True,
    )  # fmt: skip
    return kind == "contacts" or (user_id is not None and owners.exists())


def offered(ctx: TenantContext) -> dict[str, bool]:
    """Lo que quien mira podría elegir ahora en el alta (F7-13e2): el mismo `_may` que `check`,
    para que la pantalla no ofrezca lo que el alta rechaza. La frontera sigue siendo `check`."""
    return {f"sync_{kind}": _may(ctx, kind, ctx.user_id) for kind in KINDS}


def check(ctx: TenantContext, *, contacts: bool, history: bool) -> None:
    """`SyncNotAllowed` si quien da el alta no puede pedir lo que eligió: antes de llamar a Meta."""
    for kind, wanted in (("contacts", contacts), ("history", history)):
        if wanted and not _may(ctx, kind, ctx.user_id):
            raise SyncNotAllowed


def enqueue(ctx: TenantContext, account_id: UUID, *, contacts: bool, history: bool) -> None:
    """En la transacción del alta: un evento por sincronización elegida, con quien la pidió."""
    for kind, wanted in (("contacts", contacts), ("history", history)):
        if wanted:
            payload = {"sync_type": kind, "requested_by": str(ctx.user_id)}
            emit(ctx, WANTED, aggregate_type="channel_account", aggregate_id=account_id,
                 payload=payload)  # fmt: skip


def _audit(ctx: TenantContext, action: str, account_id: UUID, kind: str, **more: Any) -> None:
    changes = {f"{kind}_sync_state": more.pop("change")} if "change" in more else None
    record(ctx, action, Entity("channel_account", account_id), changes, {"sync_type": kind, **more})


def claim(
    ctx: TenantContext, account_id: UUID, kind: str, requested_by: UUID
) -> tuple[str, Credential] | None:
    """Con la cuenta bloqueada: `REQUESTED` (con quién y cuándo) y lo que la llamada necesita, o
    `None` si no se llama (ya pedida o cerrada, otra organización, ajuste apagado, ya no es Owner,
    sin credencial viva, o `EXPIRED` por llegar tarde)."""
    alias, state = require_scope(ctx), f"{kind}_sync_state"
    account = (
        ChannelAccount.objects.using(alias).select_for_update(no_key=True).annotate(db_now=Now())
        .filter(pk=account_id, deleted_at__isnull=True, platform="WHATSAPP",
                connection_mode="COEXISTENCE", **{state: "NOT_REQUESTED"}).first()
    )  # fmt: skip
    if account is None or not _may(ctx, kind, requested_by):
        return None
    live = (
        Credential.objects.using(alias)
        .filter(pk=account.credential_id, owner_id=account.pk, revoked_at__isnull=True)
        .first()
    )
    if live is None:
        return None
    found = ChannelAccount.objects.using(alias).filter(pk=account.pk)
    if account.db_now > account.coexistence_onboarded_at + WINDOW:
        found.update(**{state: "EXPIRED"})
        _audit(ctx, "channel_account.sync_expired", account.pk, kind,
               change=["NOT_REQUESTED", "EXPIRED"], reason="LATE")  # fmt: skip
        return None
    found.update(**{state: "REQUESTED", f"{kind}_sync_requested_by": requested_by,
                    f"{kind}_sync_requested_at": account.db_now})  # fmt: skip
    _audit(ctx, "channel_account.sync_requested", account.pk, kind,
           change=["NOT_REQUESTED", "REQUESTED"], requested_by=str(requested_by))  # fmt: skip
    return account.external_account_id, live


def request(organization_id: UUID, account_id: UUID, kind: str, requested_by: UUID) -> str:
    """La tarea: `claim` en su propia transacción (confirmada antes de llamar) y una sola llamada a
    Meta con el token abierto solo durante ella. Devuelve un código corto para el registro."""
    if kind not in KINDS:
        return "SKIPPED"
    ctx = TenantContext(organization_id, "celery")
    with tenant_scope(ctx):
        target = claim(ctx, account_id, kind, requested_by)
    if target is None:
        return "SKIPPED"
    number, credential = target
    try:
        token = credentials.open_token(credential)
        try:
            graph.smb_app_data(token, number, kind)
        finally:
            del token
    except Exception as error:  # noqa: BLE001 — sigue `REQUESTED`; ni el texto ni el token
        code = next((c for t, c in FAILURES if isinstance(error, t)), "ERROR")
        with tenant_scope(ctx):
            _audit(ctx, "channel_account.sync_failed", account_id, kind, reason=code)
        return code
    return "REQUESTED"


def close_stale(ctx: TenantContext, account_id: UUID) -> None:
    """Cierra (`EXPIRED`) una petición que lleva más de `WAIT` sin datos: la libreta o el historial
    siguen `REQUESTED` (con datos ya serían `IN_PROGRESS` o `COMPLETE`). Un `UPDATE` condicional,
    sin bloquear la cuenta si no hay nada que cerrar; auditado con ids."""
    alias = require_scope(ctx)
    due = ExpressionWrapper(Now() - WAIT, output_field=DateTimeField())
    for kind in KINDS:
        stale = {f"{kind}_sync_state": "REQUESTED", f"{kind}_sync_requested_at__lt": due}
        found = ChannelAccount.objects.using(alias).filter(pk=account_id, **stale)
        if found.update(**{f"{kind}_sync_state": "EXPIRED"}):
            _audit(ctx, "channel_account.sync_expired", account_id, kind,
                   change=["REQUESTED", "EXPIRED"], reason="NO_DATA")  # fmt: skip
