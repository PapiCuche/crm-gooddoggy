"""La libreta del teléfono de la coexistencia (F7-13i; ADR-032 §7, D-COEX-03), tras `ingress.route`.

Solo si la cuenta pidió la libreta (`HISTORY_OPEN` en `contacts_sync_state`; lo pone el alta de
#1322 con su ajuste y un Owner, nunca esto); si no, `NOT_AUTHORIZED` y el payload se vacía. La
primera entrada leída pasa la cuenta de `REQUESTED` a `IN_PROGRESS` con un `UPDATE` condicional, una
vez y auditada con ids. Cada ítem lee la cuenta en `FOR SHARE` (F7-13d8): un cierre o un borrado a
la vez no deja contar un ítem después de confirmarse.

Minimizada (D-COEX-03, «solo los contactos relacionados con conversaciones, minimizados», en su
lectura conservadora): la libreta **nunca** crea, cambia, fusiona ni borra un contacto del CRM y no
guarda su nombre, su usuario ni su BSUID; rellenar el nombre (ADR-032 §7) queda a decisión del
propietario. De cada `add` solo se mira, con el bloqueo del teléfono de `inbound`, si ese número
tiene o tuvo una conversación en esta cuenta (en vivo o importada) y se cuenta. Un número sin
conversación espera, con intentos acotados y sin fila en `webhook_failures` (`0084`), a que
termine un historial pedido (F7-13j); después se ignora. La ingesta guarda del contacto solo el
teléfono y el `user_id` hasta procesarlo (`meta_webhook`): el nombre nunca llega a la base.
`remove`, sin teléfono (BSUID: #1344) o con un teléfono que no vale: ignorados con su métrica.
Sin outbox, consentimientos, tareas, IA ni automatizaciones. Solo códigos en registros y auditoría.
"""

from typing import Any

from django.db import connections

from apps.audit.services import Entity, record
from apps.conversations import inbound
from apps.conversations.models import HISTORY_OPEN, ChannelAccount, Conversation
from core.observability.logging import get_logger
from core.tenancy.context import TenantContext
from core.tenancy.scope import require_scope

logger = get_logger(__name__)
KIND = "contact_sync"
WAIT_ATTEMPTS = 6  # 30 s, 2 min, 10 min, 1 h, 6 h y 6 h esperando al historial (unas 13 h)
HISTORY_RUNNING = ("REQUESTED", "IN_PROGRESS")


def receive(
    ctx: TenantContext, account_id: Any, row: dict[str, Any], attempts: int
) -> tuple[str, str | None]:
    """(estado, motivo) del ítem en el scope de la organización enrutada: `PROCESSED` (un número
    relacionado), `IGNORED` o `FAILED` (`HISTORY_WAIT`). Nada del contacto se escribe."""
    alias = require_scope(ctx)
    live = ChannelAccount.objects.using(alias).filter(
        pk=account_id, deleted_at__isnull=True, connection_mode="COEXISTENCE"
    )
    # F7-13d5: solo el primero que la ve `REQUESTED` la mueve. Antes del `FOR SHARE`: un ítem que
    # ya comparte la fila nunca pide escribirla, así que dos ítems no se bloquean en cruz.
    started = live.filter(contacts_sync_state="REQUESTED").update(contacts_sync_state="IN_PROGRESS")
    if (history_state := _open(alias, account_id)) is None:
        return "IGNORED", "NOT_AUTHORIZED"
    if started:
        record(ctx, "channel_account.contacts_sync_started", Entity("channel_account",
               account_id), {"contacts_sync_state": ["REQUESTED", "IN_PROGRESS"]})  # fmt: skip
    action = row["action"]
    status, reason = _outcome(ctx, account_id, row, history_state, attempts)
    logger.info("meta.webhook.contact_sync", channel_account_id=str(account_id), action=action,
                result=reason or "RELATED")  # fmt: skip
    return status, reason


def _open(alias: str, account_id: Any) -> str | None:
    """El `history_sync_state` de la cuenta viva en coexistencia con la libreta abierta, con la
    fila en `FOR SHARE` hasta el final del ítem (F7-13d8): un cierre (`EXPIRED`) o un borrado a la
    vez espera a que el ítem termine, o el ítem lo ve y no cuenta. Los ítems no se esperan entre
    sí (salvo al del `UPDATE` de arriba). Orden de bloqueos: la cuenta y después el teléfono,
    como el historial."""
    with connections[alias].cursor() as cursor:
        cursor.execute(
            "SELECT history_sync_state FROM public.channel_accounts WHERE id = %s"
            " AND deleted_at IS NULL AND connection_mode = 'COEXISTENCE'"
            " AND contacts_sync_state = ANY(%s) FOR SHARE",
            [account_id, list(HISTORY_OPEN)],
        )
        found = cursor.fetchone()
    return None if found is None else str(found[0])


def _outcome(
    ctx: TenantContext, account_id: Any, row: dict[str, Any], history_state: str, attempts: int
) -> tuple[str, str | None]:
    if row["action"] != "add":
        return "IGNORED", "CONTACT_REMOVE"  # nunca borra: solo se cuenta
    person = row.get("contact")
    raw = person.get("phone_number") if isinstance(person, dict) else None
    if raw in (None, ""):
        return "IGNORED", "NO_PHONE"
    if not isinstance(raw, str) or (phone := inbound.normalize_phone(raw)) is None:
        return "IGNORED", "BAD_PHONE"
    alias = require_scope(ctx)
    inbound._lock(alias, f"wa:{ctx.organization_id}:{phone}")  # el mismo que el entrante en vivo
    related = Conversation.objects.using(alias).filter(
        channel_account_id=account_id, contact__deleted_at__isnull=True,
        contact__primary_phone_e164__in=inbound.variants(phone),
    )  # fmt: skip
    if related.exists():
        return "PROCESSED", None
    if history_state in HISTORY_RUNNING and attempts <= WAIT_ATTEMPTS:
        return "FAILED", "HISTORY_WAIT"
    return "IGNORED", "NOT_RELATED"
