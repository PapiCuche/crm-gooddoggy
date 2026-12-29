"""El historial de la coexistencia (F7-13j; ADR-032 §8, E2 de D-COEX-02), tras `ingress.route`.

Solo si la cuenta lo pidió (`HISTORY_OPEN`; lo pone el alta de #1322 con un Owner, nunca esto); si
no, `NOT_AUTHORIZED` y el payload se vacía (la base lo repite: `messages_history_guard`). Por hilo
y en su transacción: el contacto (`IMPORT`, solo el teléfono) y su conversación del historial
`CLOSED` con los mensajes `HISTORY` (`commands.record_history`). Sin teléfono, solo una métrica
(BSUID: #1344). Sin outbox, ventana, «Sin responder» ni confirmaciones. Solo cifras en registros y
auditoría.

F7-13j2: la última palabra de baja o de alta del cliente en cada hilo (D-COEX-05,
`consents.history_keyword`); un contacto que la tienda borró no se vuelve a crear; cada pasada
dura `BUDGET` más un hilo (la cola propia: `ingress.process(history=True)`) y la siguiente sigue
donde quedó, sin repasar los hilos ya escritos.

F7-13j5: los hilos que se saltan a propósito salen de la pasada sin bloqueos (`_sort_out`); las
cifras del trozo son las de todas sus pasadas, leídas de la base (`_tally`); y un `from` que no se
normaliza es del negocio si sus dígitos son el número de la cuenta (`_said`).
"""

import json
import time
from collections import Counter, defaultdict
from typing import Any
from uuid import UUID

from django.db import IntegrityError
from django.db.models import Exists, OuterRef
from django.db.models.functions import Length

from apps.audit.services import Entity, record
from apps.contacts import keywords
from apps.contacts.commands import create_contact
from apps.contacts.consents import KEYWORD_AHEAD, history_keyword
from apps.contacts.models import Contact
from apps.conversations import commands, inbound, policy
from apps.conversations.models import (
    HIST,
    HISTORY_OPEN,
    ChannelAccount,
    Conversation,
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
GUARD = "messages_history_guard"  # la puerta de la base para cada mensaje importado
DECLINED = 2593109  # el negocio no compartió el historial [S7]
BYTES_MAX, THREADS_MAX, MESSAGES_MAX = 4_000_000, 5_000, 30_000  # por trozo
CONTACTS_MAX = 20_000  # contactos nuevos de toda la importación de una cuenta
ID_MAX = 200 - len(HIST)  # el id de Meta, con su espacio (`hist:`)
LAST_ATTEMPT = 8  # el intento con el que la ingesta lo da por `DEAD` (0009): ese ya no importa
WAIT_ATTEMPTS = 3  # 30 s, 2 min y 10 min esperando al trozo anterior; después, se importa igual
BUDGET = 20.0  # segundos por pasada de un trozo, muy por debajo de su reclamo (`LEASE_SECONDS`)
PREFILTER = 10_000  # ids por consulta al buscar lo ya escrito
SEPARATORS = str.maketrans("", "", "+ -().")  # cómo muestra Meta un número (`display_phone_number`)
_now = time.monotonic  # separado para que una prueba mueva el reloj
LABELS = {kind: f"{label} del historial, no disponible" for kind, label in (  # D-COEX-10
    ("image", "Imagen"), ("audio", "Audio"), ("video", "Video"), ("sticker", "Sticker"),
    ("document", "Documento"), ("media_placeholder", "Archivo"))}  # fmt: skip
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


def _imported(ctx: TenantContext, account_id: UUID) -> int:
    """Los contactos que ya creó la importación de esta cuenta, contados en `contacts` (F7-13d5):
    los `IMPORT` (también borrados) con una conversación en ella. Cuenta de más (un `IMPORT` de
    otra vía que luego habló por esta cuenta), nunca de menos: el tope no se supera."""
    talked = Conversation.objects.filter(channel_account_id=account_id, contact_id=OuterRef("pk"))
    made = Contact.objects.using(require_scope(ctx)).filter(Exists(talked))
    return made.filter(source=Contact.Source.IMPORT).count()


def receive(
    ctx: TenantContext, account_id: UUID, kind: str, chunk: dict[str, Any], attempts: int
) -> tuple[str, str | None]:
    """(estado, motivo) del ítem: `PROCESSED`, `IGNORED` o `FAILED` (`CHUNK_WAIT`). El trozo, el
    progreso y la auditoría solo se escriben al final: si algo falla antes, se reintenta entero.
    Pasado `BUDGET`, cede (`RATE_LIMITED`: no gasta un intento) si escribió algún hilo; si no,
    `CHUNK_STALLED`, que sí lo gasta: un trozo que no avanza acaba `DEAD` (nunca da vueltas).
    Si la cuenta se cierra a mitad del trozo (`EXPIRED`, F7-13d6): `NOT_AUTHORIZED`, final."""
    started = _now()
    if kind == "history_declined":
        return _declined(ctx, account_id, chunk)
    meta, counts = chunk["metadata"], Counter[str]()
    phase, order, progress = meta["phase"], meta["chunk_order"], meta["progress"]
    parsed = _threads(chunk["threads"][:THREADS_MAX], counts, _business(ctx, account_id))
    big = len(chunk["threads"]) > THREADS_MAX or counts["messages"] > MESSAGES_MAX
    if big or len(json.dumps(chunk)) > BYTES_MAX:
        logger.error("meta.webhook.history_too_large", channel_account_id=str(account_id))
        return "IGNORED", "CHUNK_TOO_LARGE"
    with tenant_scope(ctx):
        if _account(ctx, account_id) is None:
            return "IGNORED", "NOT_AUTHORIZED"
        if attempts >= LAST_ATTEMPT:  # no se repite sin fin: queda `DEAD`, con su payload
            logger.error("meta.webhook.history_chunk_failed", channel_account_id=str(account_id))
            record(ctx, "channel_account.history_chunk_failed", Entity("channel_account",
                   account_id), None, {"phase": phase, "chunk_order": order})  # fmt: skip
            return "FAILED", "CHUNK_FAILED"
        mine = HistoryChunk.objects.filter(channel_account_id=account_id)
        previous = mine.filter(phase=phase, chunk_order=order - 1)
        if order > 1 and attempts <= WAIT_ATTEMPTS and not previous.exists():
            return "FAILED", "CHUNK_WAIT"
        room = CONTACTS_MAX - _imported(ctx, account_id)
        threads = _sort_out(ctx, _pending(ctx, account_id, parsed), room, counts)
        words = keywords.table(ctx)
    # Un hilo por transacción (un fallo a medias se reintenta: lo ya escrito no se repite). Los
    # teléfonos en orden: dos trozos nunca toman en orden inverso los bloqueos de sus teléfonos.
    for phone in sorted(threads):
        if _now() - started > BUDGET:
            logger.info("meta.webhook.history_chunk_paused", channel_account_id=str(account_id),
                        threads=counts["threads"])  # fmt: skip
            return "FAILED", "RATE_LIMITED" if counts["threads"] else "CHUNK_STALLED"
        try:
            with tenant_scope(ctx):  # la base repite la puerta en cada mensaje (su disparador)
                room -= _thread(ctx, account_id, phone, threads[phone], room, counts, words)
        except IntegrityError as error:  # F7-13d6: cerrada (`EXPIRED`) a mitad del trozo
            if not _closed(ctx, account_id, error):
                raise
            logger.info("meta.webhook.history_chunk_closed", channel_account_id=str(account_id))
            return "IGNORED", "NOT_AUTHORIZED"  # final: lo escrito antes del cierre se queda
    if counts["no_phone"]:  # sin teléfono: solo el BSUID (#1344); nada se guarda
        logger.info("meta.webhook.history_no_phone", channel_account_id=str(account_id),
                    threads=counts["no_phone"])  # fmt: skip
    with tenant_scope(ctx):
        if (account := _account(ctx, account_id)) is None:
            return "IGNORED", "NOT_AUTHORIZED"
        _finish(ctx, account, phase, order, progress, counts, _tally(ctx, account_id, parsed))
    return "PROCESSED", None


def _closed(ctx: TenantContext, account_id: UUID, error: IntegrityError) -> bool:
    """¿Rechazó la base el hilo porque la cuenta ya no tiene el historial abierto? Solo entonces el
    trozo termina sin reintento; otro rechazo sigue siendo un fallo."""
    if getattr(getattr(error.__cause__, "diag", None), "constraint_name", None) != GUARD:
        return False
    with tenant_scope(ctx):
        return _account(ctx, account_id) is None


def _pending(
    ctx: TenantContext, account_id: UUID, threads: dict[str, list[commands.Said]]
) -> dict[str, list[commands.Said]]:
    """Los hilos con algún mensaje sin escribir, en vivo o importado (sus dos formas), sin tomar
    los bloqueos de sus teléfonos: una pasada retomada no repasa lo hecho."""
    ids = [said.external for found in threads.values() for said in found]
    mine = Message.objects.using(require_scope(ctx)).filter(channel_account_id=account_id)
    known: set[str] = set()
    for at in range(0, len(ids), PREFILTER):
        part = ids[at : at + PREFILTER]
        found = mine.filter(external_message_id__in=[*part, *(HIST + k for k in part)])
        known |= {k.removeprefix(HIST) for k in found.values_list(
            "external_message_id", flat=True)}  # fmt: skip
    return {p: said for p, said in threads.items() if any(s.external not in known for s in said)}


def _sort_out(
    ctx: TenantContext, threads: dict[str, list[commands.Said]], room: int, counts: Counter[str]
) -> dict[str, list[commands.Said]]:
    """F7-13j5: los hilos que se saltan a propósito salen de la pasada con una sola lectura y sin
    los bloqueos de sus teléfonos: el de un contacto que la tienda borró (`deleted`) y, sin sitio
    en el tope, el de uno nuevo (`contact_cap`). Así nunca gastan `BUDGET` y no cuentan como
    avance: una pasada sin hilos escritos sigue siendo `CHUNK_STALLED`. `_thread` repite las dos
    reglas bajo el bloqueo; un contacto que cambie entretanto (lo crea un entrante en vivo) puede
    quedarse sin el historial de este trozo, como antes según cuándo llegara."""
    forms = {form: phone for phone in threads for form in inbound.variants(phone)}
    people = Contact.objects.using(require_scope(ctx)).filter(primary_phone_e164__in=list(forms))
    live, gone = set[str](), set[str]()
    for form, deleted in people.values_list("primary_phone_e164", "deleted_at"):
        (live if deleted is None else gone).add(forms[form])
    kept = {}
    for phone, said in threads.items():
        if phone not in live and (phone in gone or room <= 0):
            counts["deleted" if phone in gone else "contact_cap"] += 1
        else:
            kept[phone] = said
    return kept


def _business(ctx: TenantContext, account_id: UUID) -> str | None:
    """El número de la cuenta, el que dio Meta al conectarla (`display_identifier`), o `None` si
    no se conoce o no es un número."""
    with tenant_scope(ctx):
        found = ChannelAccount.objects.filter(pk=account_id).values_list("display_identifier")
        return _number(next(iter(found.first() or ()), None))


def _number(raw: Any) -> str | None:
    """Un número escrito con `+`, espacios, guiones, puntos o paréntesis, en E.164; o `None`."""
    if not isinstance(raw, str) or not raw.isascii():
        return None
    return inbound.normalize_phone(raw.translate(SEPARATORS))


def _threads(
    raw: list[Any], counts: Counter[str], business: str | None
) -> dict[str, list[commands.Said]]:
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
            if isinstance(message, dict) and (one := _said(phone, message, business)) is not None:
                found[phone].append(one)
            else:
                counts["skipped"] += 1
    return found


def _said(phone: str, message: dict[str, Any], business: str | None) -> commands.Said | None:
    """ADR-032 §8: del cliente si trae su BSUID o su teléfono (primero: nada lo cambia, tampoco el
    número de la cuenta); del negocio si su `from` es otro número válido, como antes (D-1455-1),
    o, cuando se conoce el de la cuenta, si sus dígitos son ese número aunque no se normalice. Lo
    demás (sin `from`, o uno que no es un número) sigue siendo del cliente."""
    at, external = inbound.instant(message.get("timestamp")), message.get("id")
    kind = message.get("type")
    if at is None or not isinstance(kind, str) or not isinstance(external, str):
        return None
    if (
        not 1 <= len(external) <= ID_MAX
        or external != external.strip()
        or not external.isprintable()
    ):
        return None
    sender, strict = _number(message.get("from")), inbound.normalize_phone(message.get("from"))
    customer = "from_user_id" in message or sender == phone
    mine = customer or not (strict is not None or (business is not None and sender == business))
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
    counts: Counter[str], words: dict[str, str],
) -> int:  # fmt: skip
    """Un hilo en la transacción del scope; devuelve cuántos contactos creó (0 o 1)."""
    alias = require_scope(ctx)
    inbound._lock(alias, f"wa:{ctx.organization_id}:{phone}")  # el mismo que el entrante en vivo
    contact, made = inbound._find(alias, account_id, inbound.variants(phone)), 0
    if contact is None:
        gone = Contact.objects.using(alias).filter(deleted_at__isnull=False)
        if gone.filter(primary_phone_e164__in=inbound.variants(phone)).exists():
            counts["deleted"] += 1  # la tienda lo borró: lo importado no lo vuelve a crear
            return 0
        if room <= 0:
            counts["contact_cap"] += 1
            return 0
        contact = create_contact(  # minimizado (D-COEX-03): solo el teléfono
            ctx, display_name=phone, primary_phone_e164=phone, source=Contact.Source.IMPORT
        )
        made = 1
    commands.record_history(ctx, contact_id=contact.pk, channel_account_id=account_id, said=said)
    counts["threads"] += 1  # el avance de esta pasada; las cifras del trozo, `_tally`
    _consent(ctx, account_id, contact.pk, words)
    return made


def _consent(ctx: TenantContext, account_id: UUID, contact_id: UUID, words: dict[str, str]) -> None:
    """D-COEX-05, con la regla conservadora de la revisión (F7-13j2), igual en un trozo o en varios,
    en cualquier orden y en cualquier cuenta: si el cliente escribió alguna baja en lo importado de
    esta cuenta, la última revoca aunque después escribiera un alta; si no, su última alta solo
    levanta una baja por palabra anterior a la importación y nunca si hay una baja importada en
    otra cuenta (`consents.history_keyword`). Un alta cuya hora se recortó al importarla (futura,
    o a menos de `KEYWORD_AHEAD` de ese momento) no cuenta: 60 s más estricta que en vivo.
    Evidencia: el mensaje importado. Lo llegado en vivo ya lo aplicó el entrante."""
    past = Message.objects.using(require_scope(ctx)).filter(origin="HISTORY")
    mine = past.filter(channel_account_id=account_id)
    said = (
        mine.filter(
            conversation__contact_id=contact_id, direction="INBOUND", message_type=MessageType.TEXT
        )
        .annotate(size=Length("body"))
        .filter(size__lte=keywords.TEXT_MAX)
    )
    stop = alta = None
    for pk, at, made, body in said.order_by("-provider_timestamp", "-pk").values_list(
        "pk", "provider_timestamp", "created_at", "body"
    ).iterator():  # fmt: skip
        action = keywords.match(words, body)
        if action == keywords.OPT_OUT:
            stop = (pk, at)
            break
        if action == keywords.OPT_IN and alta is None and at <= made - KEYWORD_AHEAD:
            alta = (pk, at)
    if (found := stop or alta) is None:
        return
    changed = history_keyword(
        ctx, contact_id=contact_id, channel=policy.CONSENT_CHANNELS["WHATSAPP"],
        purpose="ALL_PROACTIVE", stop=stop is not None, said_at=found[1],
        evidence={"message_id": str(found[0])},
        imported=lambda pk: _when(past, pk),  # de cualquier cuenta
        stopped=lambda: _stopped(past.filter(conversation__contact_id=contact_id), words),
    )  # fmt: skip
    logger.info("meta.webhook.history_consent_keyword", stop=stop is not None, changed=changed)


def _stopped(said: Any, words: dict[str, str]) -> bool:
    """¿Escribió el cliente alguna baja en lo importado, en cualquier cuenta?"""
    texts = (
        said.filter(direction="INBOUND", message_type=MessageType.TEXT)
        .annotate(size=Length("body"))
        .filter(size__lte=keywords.TEXT_MAX)
    )
    bodies = texts.values_list("body", flat=True).iterator()
    return any(keywords.match(words, body) == keywords.OPT_OUT for body in bodies)


def _when(past: Any, pk: str) -> Any:
    """La hora de ese mensaje importado (de cualquier cuenta), o `None` si no lo es."""
    try:
        UUID(pk)
    except ValueError:
        return None
    return past.filter(pk=pk).values_list("provider_timestamp", flat=True).first()


def _tally(
    ctx: TenantContext, account_id: UUID, threads: dict[str, list[commands.Said]]
) -> dict[str, int]:
    """F7-13j5: las cifras de todo el trozo, leídas de la base al terminarlo (lo de todas sus
    pasadas y reintentos): sus mensajes importados en esta cuenta (no lo llegado en vivo), sus
    conversaciones del historial y los contactos `IMPORT` cuya conversación aquí empieza con un
    mensaje de este trozo. Cuenta de más un `IMPORT` que ya existía (de otra vía, o creado por el
    historial de otra cuenta), como el tope; o un mensaje que otro trozo con los mismos ids ya
    importó. Nunca de menos."""
    alias, ids = require_scope(ctx), [HIST + s.external for f in threads.values() for s in f]
    mine = Message.objects.using(alias).filter(channel_account_id=account_id, origin="HISTORY")
    found: dict[str, UUID] = {}
    for at in range(0, len(ids), PREFILTER):
        part = mine.filter(external_message_id__in=ids[at : at + PREFILTER])
        found.update(part.values_list("external_message_id", "conversation_id"))
    convos = Conversation.objects.using(alias).filter(pk__in=set(found.values()))
    made = convos.filter(contact__source=Contact.Source.IMPORT).values_list("pk", flat=True)
    first = mine.filter(conversation_id__in=list(made)).order_by(
        "conversation_id", "created_at", "id").distinct("conversation_id")  # fmt: skip
    started = first.values_list("external_message_id", flat=True)
    return {"threads": len(set(found.values())), "messages": len(found),
            "contacts": sum(k in found for k in started)}  # fmt: skip


def _finish(
    ctx: TenantContext, account: ChannelAccount, phase: int, order: int, progress: int,
    counts: Counter[str], tally: dict[str, int],
) -> None:  # fmt: skip
    """El trozo queda anotado (una vez), el progreso solo sube y el estado solo avanza. Las cifras
    son las de todo el trozo (`_tally`, F7-13j5)."""
    figures = tally | {"skipped": counts["skipped"]}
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
    metadata = figures | {"phase": phase, "chunk_order": order} | {
        k: counts[k] for k in ("no_phone", "contact_cap", "deleted")}  # fmt: skip
    record(ctx, "channel_account.history_chunk", Entity("channel_account", account.pk), changes,
           metadata)  # fmt: skip
    logger.info("meta.webhook.history_chunk", channel_account_id=str(account.pk), **metadata)


def _declined(ctx: TenantContext, account_id: UUID, chunk: dict[str, Any]) -> tuple[str, Any]:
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
