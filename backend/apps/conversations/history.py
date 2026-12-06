"""El historial de la coexistencia (F7-13j; ADR-032 §8, E2 de D-COEX-02): los trozos `history`
ya enrutados por `ingress.route` (cuenta viva en coexistencia de esa organización, WABA cruzado).

Solo se importa si la cuenta pidió el historial (`history_sync_state` en `HISTORY_OPEN`; lo pone el
alta de #1322 con un Owner, nada de aquí); si no, el ítem se ignora (`NOT_AUTHORIZED`) y su
payload se vacía. La base lo repite con `messages_history_guard`. Cada hilo, en su propia
transacción y bajo el bloqueo del teléfono del entrante en vivo: el contacto (origen `IMPORT`, el
teléfono como nombre, nada más del payload) y su conversación del historial, `CLOSED`, con los
mensajes `HISTORY` (`commands.record_history`). Sin teléfono, el hilo no se importa (solo una
métrica: la identidad por BSUID es #1344). Sin eventos del outbox: ni IA, ni automatizaciones, ni
avisos, ni pantalla; ni ventana, ni «Sin responder», ni confirmaciones, ni palabras de baja.

Un trozo que llega antes que el anterior de su fase espera (`CHUNK_WAIT`, `WAIT_ATTEMPTS`
intentos) y después se importa igual; repetir un trozo no duplica nada (el índice de
`external_message_id`). Nada de aquí registra un teléfono, un nombre ni un texto: solo cifras.
"""

import json
import time
from collections import Counter, defaultdict
from typing import Any
from uuid import UUID

from django.db.models import Sum

from apps.audit.services import Entity, record
from apps.contacts.commands import create_contact
from apps.contacts.models import Contact
from apps.conversations import commands, inbound
from apps.conversations.models import (
    HISTORY_OPEN,
    ChannelAccount,
    HistoryChunk,
    Message,
    MessageType,
)
from core.observability.logging import get_logger
from core.tenancy.context import TenantContext
from core.tenancy.scope import require_scope, tenant_scope
from core.text import shows_all

logger = get_logger(__name__)
KINDS = ("history", "history_declined")
DECLINED = 2593109  # el negocio no compartió el historial [S7]
BYTES_MAX, THREADS_MAX, MESSAGES_MAX = 4_000_000, 5_000, 30_000  # por trozo
CONTACTS_MAX = 20_000  # contactos nuevos de toda la importación de una cuenta
WAIT_ATTEMPTS = 3  # 30 s, 2 min y 10 min esperando al trozo anterior; después, se importa igual
BUDGET = 20.0  # segundos de una pasada: lo que falte, al minuto siguiente (el reclamo dura 60 s)
_now = time.monotonic  # separado para que una prueba mueva el reloj
LABELS = {  # D-COEX-10: sin medios del historial, una frase fija
    kind: f"{label} del historial, no disponible"
    for kind, label in (("image", "Imagen"), ("audio", "Audio"), ("video", "Video"),
                        ("sticker", "Sticker"), ("document", "Documento"),
                        ("media_placeholder", "Archivo"))
}  # fmt: skip
GENERIC = "Mensaje del historial, no disponible"
STATUSES = {"SENT": "SENT", "PENDING": "SENT", "DELIVERED": "DELIVERED", "READ": "READ",
            "PLAYED": "READ", "ERROR": "FAILED"}  # fmt: skip


def _account(ctx: TenantContext, account_id: UUID) -> ChannelAccount | None:
    """La cuenta, bloqueada, solo si sigue viva en coexistencia y con el historial pedido."""
    live = ChannelAccount.objects.using(require_scope(ctx)).select_for_update(no_key=True)
    return live.filter(
        pk=account_id, deleted_at__isnull=True, connection_mode="COEXISTENCE",
        history_sync_state__in=HISTORY_OPEN,
    ).first()  # fmt: skip


def receive(
    ctx: TenantContext, account_id: UUID, kind: str, chunk: dict[str, Any], attempts: int
) -> tuple[str, str | None]:
    """(estado, motivo) del ítem: `PROCESSED`, `IGNORED` o `FAILED` (`CHUNK_WAIT`, o
    `RATE_LIMITED` si la pasada agotó `BUDGET`: la siguiente sigue donde quedó)."""
    if kind == "history_declined":
        return _declined(ctx, account_id, chunk)
    meta, counts = chunk["metadata"], Counter[str]()
    phase, order, progress = meta["phase"], meta["chunk_order"], meta["progress"]
    threads = _threads(chunk["threads"][:THREADS_MAX], counts)
    big = len(chunk["threads"]) > THREADS_MAX or counts["messages"] > MESSAGES_MAX
    if big or len(json.dumps(chunk)) > BYTES_MAX:
        logger.error("meta.webhook.history_too_large", channel_account_id=str(account_id))
        return "IGNORED", "CHUNK_TOO_LARGE"
    with tenant_scope(ctx):
        if _account(ctx, account_id) is None:
            return "IGNORED", "NOT_AUTHORIZED"
        mine = HistoryChunk.objects.filter(channel_account_id=account_id)
        previous = mine.filter(phase=phase, chunk_order=order - 1)
        if order > 1 and attempts <= WAIT_ATTEMPTS and not previous.exists():
            return "FAILED", "CHUNK_WAIT"
        room = CONTACTS_MAX - (mine.aggregate(n=Sum("contacts"))["n"] or 0)
        ids = [s.external for said in threads.values() for s in said]
        known = set(  # lo ya importado (o llegado en vivo): un trozo retomado no lo repasa
            Message.objects.filter(channel_account_id=account_id, external_message_id__in=ids)
            .values_list("external_message_id", flat=True)
        )  # fmt: skip
    began = _now()
    for phone in sorted(threads):  # el orden de los bloqueos: ningún ciclo entre dos trozos
        if not (said := [s for s in threads[phone] if s.external not in known]):
            continue
        if _now() - began > BUDGET:  # sigue en el siguiente minuto, sin gastar un intento
            logger.info("meta.webhook.history_paused", channel_account_id=str(account_id))
            return "FAILED", "RATE_LIMITED"
        with tenant_scope(ctx):  # la base repite la puerta en cada mensaje (su disparador)
            room -= _thread(ctx, account_id, phone, said, room, counts)
    if counts["no_phone"]:  # sin teléfono: solo el BSUID (#1344); nada se guarda
        logger.info("meta.webhook.history_no_phone", channel_account_id=str(account_id),
                    threads=counts["no_phone"])  # fmt: skip
    with tenant_scope(ctx):
        if (account := _account(ctx, account_id)) is None:
            return "IGNORED", "NOT_AUTHORIZED"
        _finish(ctx, account, phase, order, progress, counts)
    return "PROCESSED", None


def _threads(raw: list[Any], counts: Counter[str]) -> dict[str, list[commands.Said]]:
    """Los mensajes válidos de cada teléfono (dos hilos del mismo, juntos). Un mensaje sin id,
    hora o tipo que valgan se descarta solo (`skipped`)."""
    found: dict[str, list[commands.Said]] = defaultdict(list)
    for thread in raw:
        context = thread.get("context") if isinstance(thread, dict) else None
        said = thread.get("messages") if isinstance(thread, dict) else None
        wa_id = context.get("wa_id") if isinstance(context, dict) else None
        phone = inbound.normalize_phone(thread.get("id", wa_id) if isinstance(thread, dict) else 0)
        counts["messages"] += len(said) if isinstance(said, list) else 0
        if phone is None or not isinstance(said, list):
            counts["no_phone"] += 1
            continue
        for message in said:
            if isinstance(message, dict) and (one := _said(phone, message)) is not None:
                found[phone].append(one)
            else:
                counts["skipped"] += 1
    return found


def _said(phone: str, message: dict[str, Any]) -> commands.Said | None:
    at, external = inbound.instant(message.get("timestamp")), message.get("id")
    kind = message.get("type")
    if at is None or not isinstance(kind, str) or not isinstance(external, str):
        return None
    if not 1 <= len(external) <= 200 or external != external.strip() or not external.isprintable():
        return None
    mine = "from_user_id" in message or inbound.normalize_phone(message.get("from")) == phone
    text = message.get("text")
    raw = text.get("body") if kind == "text" and isinstance(text, dict) else None
    body = inbound.clean_text(raw) if isinstance(raw, str) else ""
    shown = kind == "text" and inbound.visible(body) and shows_all(body)
    status = message.get("history_context")
    found = status.get("status") if isinstance(status, dict) else None
    return commands.Said(
        external=external, at=at, inbound=mine,
        body=body if shown else LABELS.get(kind, GENERIC),
        message_type=MessageType.TEXT if shown else MessageType.UNSUPPORTED,
        delivery=None if mine else STATUSES.get(str(found).upper(), "SENT"),
    )  # fmt: skip


def _thread(
    ctx: TenantContext, account_id: UUID, phone: str, said: list[commands.Said], room: int,
    counts: Counter[str],
) -> int:  # fmt: skip
    """Un hilo en la transacción del scope; devuelve cuántos contactos creó (0 o 1)."""
    alias = require_scope(ctx)
    inbound._lock(alias, f"wa:{ctx.organization_id}:{phone}")  # el mismo que el entrante en vivo
    contact, made = inbound._find(alias, account_id, inbound.variants(phone)), 0
    if contact is None:
        if room <= 0:
            counts["contact_cap"] += 1
            return 0
        contact = create_contact(  # minimizado (D-COEX-03): solo el teléfono
            ctx, display_name=phone, primary_phone_e164=phone, source=Contact.Source.IMPORT
        )
        made = 1
    counts["messages_new"] += commands.record_history(
        ctx, contact_id=contact.pk, channel_account_id=account_id, said=said
    )
    counts["threads"], counts["contacts"] = counts["threads"] + 1, counts["contacts"] + made
    return made


def _finish(
    ctx: TenantContext, account: ChannelAccount, phase: int, order: int, progress: int,
    counts: Counter[str],
) -> None:  # fmt: skip
    """El trozo queda anotado (una vez), el progreso solo sube y el estado solo avanza."""
    figures = {k: counts[k] for k in ("threads", "contacts", "skipped")}
    figures["messages"] = counts["messages_new"]
    HistoryChunk.objects.bulk_create(
        [HistoryChunk(organization_id=ctx.organization_id, channel_account_id=account.pk,
                      phase=phase, chunk_order=order, progress=progress, **figures)],
        ignore_conflicts=True,
    )  # fmt: skip
    new = max(account.history_sync_progress, progress)
    state = "COMPLETE" if new == 100 else "IN_PROGRESS"
    before = (account.history_sync_state, account.history_sync_progress)
    if before != (state, new):
        ChannelAccount.objects.filter(pk=account.pk).update(
            history_sync_state=state, history_sync_progress=new
        )
    changes = {"history_sync_state": [before[0], state], "history_sync_progress": [before[1], new]}
    metadata = figures | {"phase": phase, "chunk_order": order, "no_phone": counts["no_phone"],
                          "contact_cap": counts["contact_cap"]}  # fmt: skip
    record(ctx, "channel_account.history_chunk", Entity("channel_account", account.pk), changes,
           metadata)  # fmt: skip
    logger.info("meta.webhook.history_chunk", channel_account_id=str(account.pk), **metadata)


def _declined(
    ctx: TenantContext, account_id: UUID, chunk: dict[str, Any]
) -> tuple[str, str | None]:
    """`2593109`: el negocio no compartió el historial; la cuenta queda `DECLINED`, visible."""
    errors = chunk.get("errors")
    listed = errors if isinstance(errors, list) else []
    codes = {e.get("code") for e in listed if isinstance(e, dict)}
    if DECLINED not in codes:
        logger.warning("meta.webhook.history_error", channel_account_id=str(account_id))
        return "IGNORED", "HISTORY_ERROR"
    with tenant_scope(ctx):
        found = ChannelAccount.objects.select_for_update(no_key=True).filter(
            pk=account_id, deleted_at__isnull=True, connection_mode="COEXISTENCE"
        ).values_list("history_sync_state", flat=True).first()  # fmt: skip
        if found == "DECLINED":
            return "PROCESSED", None  # otro rechazo: nada cambia
        if found not in ("REQUESTED", "IN_PROGRESS"):
            return "IGNORED", "NOT_AUTHORIZED"
        ChannelAccount.objects.filter(pk=account_id).update(history_sync_state="DECLINED")
        record(ctx, "channel_account.history_declined", Entity("channel_account", account_id),
               {"history_sync_state": [found, "DECLINED"]})  # fmt: skip
    logger.info("meta.webhook.history_declined", channel_account_id=str(account_id))
    return "PROCESSED", None
