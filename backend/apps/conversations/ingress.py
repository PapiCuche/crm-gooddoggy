"""La ingesta de los webhooks de Meta (F7-03b y F7-03c; ADR-029 §3 y §4): guardar cada ítem
firmado, reclamarlo, enrutarlo al tenant y cerrarlo.

`webhook_ingress` y `webhook_failures` son de plataforma: `crm_app` no tiene ningún privilegio
sobre ellas y solo entra por las funciones `SECURITY DEFINER` de las migraciones (`0008`: insertar;
`0009`: el resto; `0033`: registrar un rechazo). Aquí está todo lo que las llama. El enrutado
**nunca** usa la organización que diga el payload: sale de `resolve_channel_account` (la cuenta
que la propia organización registró), y el procesador solo enruta y marca: un ítem enrutado queda
`PROCESSED` sin efecto hasta F7-04.

Instagram y Messenger (F7b-04b, ADR-035 §4) se guardan con las versiones `_social` de las funciones
y se enrutan por `resolve_social_account` (la cuenta viva de ese `entry.id` firmado), con el cruce
obligatorio de la cuenta del evento (`ACCOUNT_MISMATCH`) antes de escribir nada.
"""

import json
import math
import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from django.db import DataError, connection, transaction
from psycopg.types.json import Jsonb

from apps.audit.services import Entity, record
from apps.conversations import accounts, contacts_sync, delivery, history, inbound
from apps.conversations.models import META_ID, ChannelAccount
from core.ids import new_id
from core.observability.logging import get_logger
from core.tenancy.context import ActorType, TenantContext
from core.tenancy.scope import tenant_scope

logger = get_logger(__name__)
PROVIDER = "meta"
LEASE_SECONDS = 60  # el reclamo caduca: un proceso que muere no deja el ítem para siempre
BROKER_WAIT = 3  # segundos que la ruta pública espera a un broker que no contesta
_NO_WAIT = {"max_retries": 0, "socket_connect_timeout": BROKER_WAIT, "socket_timeout": BROKER_WAIT}
REFUSABLE = ("22023", "22P05")  # el rechazo de la propia función y un carácter que no se traduce
UNKNOWN_AFTER = 3  # intentos tras los que un estado sin mensaje se cierra como `IGNORED`
WAKE_EVERY = 1.0  # segundos entre dos avisos de un mismo proceso: el resto lo recoge el barrido
_last_wake = 0.0
# F7-13f (ADR-032 §3): las clases de la coexistencia, solo para una cuenta `COEXISTENCE`.
COEXISTENCE = ("echo", "history", "history_declined", "contact_sync")
# F7-13g: un eco espera a un envío del CRM que sigue `SENDING` estos intentos (30 s, 2, 10 y 60 min
# de espera: más que el plazo de `SENDING`, 15 min); después se registra.
ECHO_RACE_ATTEMPTS = 4
PARENT_MAX = 100  # cuentas por WABA; la función devuelve una más para saber si hay más
_now = time.monotonic  # separado para que una prueba mueva el reloj


@dataclass(frozen=True, slots=True)
class Claimed:
    id: UUID
    kind: str
    waba_id: str | None
    phone_number_id: str | None
    payload: dict[str, Any]
    attempts: int
    platform: str = "WHATSAPP"
    routing_id: str | None = None


def clean(value: Any) -> Any:
    """El payload sin lo que `jsonb` no guarda y un cliente podría escribir: `\\u0000` (se sustituye
    por U+FFFD) y los sustitutos sueltos (por `?`). La profundidad ya está acotada (`MAX_DEPTH`)."""
    if isinstance(value, float) and not math.isfinite(value):
        return None  # `1e999` llega como infinito, y `jsonb` no guarda `Infinity`: un 503 eterno
    if isinstance(value, str):
        return value.replace("\x00", "\ufffd").encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {clean(key): clean(item) for key, item in value.items()}
    return value


def _call(sql: str, params: list[Any]) -> list[tuple[Any, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        rows: list[tuple[Any, ...]] = cursor.fetchall()
        return rows


def _bound(sql: str, params: list[Any]) -> list[tuple[Any, ...]]:
    """Como `_call`, pero con los parámetros aparte (`$1…`) y no escritos en el texto: si la base
    rechaza la sentencia, su registro de errores la copia sin el payload (textos, teléfonos y
    nombres de clientes). Es la misma conexión y la misma transacción de Django, así que los puntos
    de guardado de `atomic` siguen valiendo; la conexión entera no cambia de modo. Los valores
    tampoco salen por `log_parameter_max_length_on_error`, que queda en 0 (su valor por omisión)."""
    connection.ensure_connection()
    with connection.wrap_database_errors, psycopg.Cursor(connection.connection) as cursor:
        cursor.execute(sql, params, prepare=False)  # sin sentencias preparadas: vale con un pool
        return cursor.fetchall()


def insert(kind: str, key: str, waba_id: str, number: str | None, payload: dict[str, Any]) -> bool:
    """Guarda un ítem validado, idempotente por `(proveedor, clave)`. Devuelve si era nuevo."""
    sql = "SELECT public.webhook_ingress_insert(%s, %s, %s, %s, %s, %s)"
    found = _bound(sql, [PROVIDER, key, kind, waba_id, number, Jsonb(clean(payload))])
    return found[0][0] is not None


def refuse(item: Any, sqlstate: str) -> bool:
    """Registra un ítem que la base nunca guardará: `DEAD`, sin payload y con el motivo
    `REFUSED_<sqlstate>` en `webhook_failures`, para que se vea y alerte. El hash lo calcula la
    base igual que al guardar: el de `proveedor:clave` en WhatsApp (F7-13d10), nunca del payload.
    Idempotente por clave, y nunca toca un ítem que ya estaba guardado. Devuelve si era nuevo."""
    reason = f"REFUSED_{sqlstate}"
    sql = "SELECT public.webhook_ingress_refuse(%s, %s, %s, %s, %s, %s, %s)"
    payload = Jsonb(clean(item.payload))
    args = [PROVIDER, item.key, item.kind, item.waba_id, item.phone_number_id, payload, reason]
    if getattr(item, "platform", "WHATSAPP") != "WHATSAPP":  # con plataforma y `entry.id`
        sql = sql.replace("refuse(", "refuse_social(")
        args[3:5] = [item.platform, item.routing_id]
    return _bound(sql, args)[0][0] is not None


def _insert_all(pairs: list[tuple[UUID, Any]]) -> int:
    """Todos los ítems en una sola sentencia, en el orden dado; devuelve cuántos eran nuevos. En
    WhatsApp cada uno lleva su id (F7-13d20, `0099`); Instagram y Messenger, el de la base."""
    social = getattr(pairs[0][1], "platform", "WHATSAPP") != "WHATSAPP"  # un solo `object`
    rows = [
        {"k": i.key, "t": i.kind, "p": clean(i.payload)}
        | ({"w": i.platform, "n": i.routing_id} if social else
           {"w": i.waba_id, "n": i.phone_number_id, "i": str(id_)})
        for id_, i in pairs
    ]  # fmt: skip
    sql = (  # la función, volátil, se evalúa después del `ORDER BY`: en el orden dado
        "SELECT count(s.id) FROM (SELECT public.webhook_ingress_insert_with_id(%s, e->>'k',"
        " e->>'t', e->>'w', e->>'n', e->'p', (e->>'i')::uuid) AS id"
        " FROM jsonb_array_elements(%s) WITH ORDINALITY AS a(e, n) ORDER BY a.n) AS s"
    )
    if social:  # la versión con plataforma y `entry.id` (0040): mismo orden de argumentos
        sql = sql.replace("insert_with_id(", "insert_social(").replace(", (e->>'i')::uuid", "")
    return int(_bound(sql, [PROVIDER, Jsonb(rows)])[0][0])


def _store(items: list[tuple[UUID, Any]], refused: list[Any]) -> int:
    """Intenta el lote entero con un solo punto de guardado; si la base rechaza un ítem, deshace
    ese intento y prueba cada mitad, hasta aislarlo y registrarlo con `refuse`. Unos 2·log2(n)
    puntos de guardado por ítem rechazado, no uno por ítem: más de 64 desbordan la caché de
    subtransacciones del proceso y frenan las instantáneas de todas las sesiones."""
    try:
        with transaction.atomic():
            return _insert_all(items)
    except DataError as error:  # nunca lo guardará: un 503 lo repetiría 7 días en vano
        state = getattr(error.__cause__, "sqlstate", None)
        if state not in REFUSABLE:
            raise  # un error de la base, no de un ítem: la ruta responde 503 y Meta reintenta
        if len(items) > 1:
            half = len(items) // 2
            return _store(items[:half], refused) + _store(items[half:], refused)
        refuse(items[0][1], state)
        refused.append(items[0][1])
        return 0


def arrival_ids(items: list[Any]) -> list[UUID]:
    """Un id (`uuidv7`) por ítem, crecientes en el orden de llegada del payload (F7-13d20): el
    reclamo va por `next_attempt_at, id` y el chat, por el id del mensaje que sale de ahí. Los
    estados, después de lo demás de la entrega, como cuando la clave ordenaba (`wa:status:` es el
    último prefijo): un estado no se adelanta al mensaje o al eco que confirma. Se ordenan los ids
    generados: crecientes aunque otro hilo del proceso genere a la vez."""
    ids = sorted(new_id() for _ in items)
    order = sorted(range(len(items)), key=lambda n: (items[n].kind == "status", n))
    found = dict(zip(order, ids, strict=True))
    return [found[n] for n in range(len(items))]


def store(items: list[Any]) -> int:
    """Guarda todos los ítems de una entrega en una transacción. Se insertan en orden de clave (dos
    entregas que se solapan bloquean en el mismo orden, también con la imagen anterior), pero cada
    uno lleva el id de su llegada (`arrival_ids`). Un ítem que la base rechaza (`DataError`) no
    envenena el lote: queda registrado con `refuse` y el resto se guarda. Cualquier otro error
    deshace la entrega entera y sube (la ruta responde 503 y Meta reintenta; repetir no duplica).
    Devuelve cuántos eran nuevos."""
    refused: list[Any] = []
    pairs = sorted(zip(arrival_ids(items), items, strict=True), key=lambda pair: pair[1].key)
    with transaction.atomic():
        new = _store(pairs, refused) if items else 0
    if refused:
        logger.error("meta.webhook.refused", count=len(refused))  # solo cuántos, nunca el contenido
    return new


def claim(
    limit: int = 50, lease: int = LEASE_SECONDS, history: bool | None = None
) -> list[Claimed]:
    """Reclama un lote y lo entrega en orden de llegada (`uuidv7`): la función elige los ítems por
    su `ORDER BY`, pero su `UPDATE … RETURNING` los devuelve en el orden físico de la tabla, y una
    BAJA procesada después de su ALTA dejaba la baja (TEST-FLAKY-02, #934). F7-13j2: con
    `history`, solo los trozos del historial (`True`) o solo lo demás (`False`); sin él, todo."""
    sql, args = "SELECT * FROM public.webhook_ingress_claim(%s, %s) ORDER BY id", [limit, lease]
    if history is not None:
        sql = "SELECT * FROM public.webhook_ingress_claim_kinds(%s, %s, %s) ORDER BY id"
        args.append(history)
    rows = _call(sql, args)
    # El jsonb llega como texto por el cursor de Django.
    return [Claimed(r[0], r[1], r[2], r[3], json.loads(r[4]), *r[5:8]) for r in rows]


def mark(
    item: Claimed,
    status: str,
    organization_id: UUID | None = None,
    channel_account_id: UUID | None = None,
    reason: str | None = None,
) -> str | None:
    """Cierra un ítem reclamado; devuelve su estado final (`DEAD` si agotó los intentos) o `None`
    si ya no estaba reclamado por este intento (caducó y lo tiene otro, o ya se cerró)."""
    sql = "SELECT public.webhook_ingress_mark(%s, %s, %s, %s, %s, %s)"
    found = _call(
        sql, [item.id, item.attempts, status, organization_id, channel_account_id, reason]
    )
    return found[0][0]  # type: ignore[no-any-return]


def listing(status: str | None = None, limit: int = 50) -> list[tuple[Any, ...]]:
    """Solo metadatos, sin el payload (para el panel de F7-11)."""
    return _call("SELECT * FROM public.webhook_ingress_list(%s, %s)", [status, limit])


def resume_history(item_id: UUID) -> int | None:
    """F7-13j3: un trozo del historial `DEAD` (con su payload) vuelve a la cola con 0 intentos;
    devuelve los que tenía, o `None` si el ítem no es eso (y nada cambia). No toca la llegada."""
    found = _call("SELECT public.webhook_ingress_resume_history(%s)", [item_id])
    return found[0][0]  # type: ignore[no-any-return]


def purge(days: int = 90, limit: int = 1000) -> int:
    """Borra lo que lleva más de `days` días (90 es el tope, no el plazo normal)."""
    return int(_call("SELECT public.webhook_ingress_purge(%s, %s)", [days, limit])[0][0])


def resolve(platform: str, number: str) -> tuple[UUID, UUID] | None:
    """(organización, cuenta) de la cuenta viva de ese número, o `None`: sin enumerar nada más."""
    found = _call("SELECT * FROM public.resolve_channel_account(%s, %s)", [platform, number])
    return (found[0][0], found[0][1]) if found else None


def resolve_parent(waba_id: str) -> list[tuple[UUID, UUID]]:
    """(organización, cuenta) de cada cuenta viva de WhatsApp de ese WABA (F7-13f), sin nada más.
    El WABA va aparte (`_bound`): nunca en el texto de la sentencia ni en su registro de errores."""
    sql = "SELECT * FROM public.resolve_channel_accounts_by_parent(%s, %s)"
    return [(row[0], row[1]) for row in _bound(sql, ["WHATSAPP", waba_id])]


def resolve_social(platform: str, external_id: str) -> tuple[UUID, UUID] | None:
    """(organización, cuenta) de la cuenta viva de Instagram o Messenger de ese `entry.id` firmado
    (ADR-035 §4), o `None`: la organización nunca sale del payload."""
    sql = "SELECT * FROM public.resolve_social_account(%s, %s)"
    found = _bound(sql, [platform, external_id])  # el id, aparte: nunca en el texto ni en el log
    return (found[0][0], found[0][1]) if found else None


def wake() -> None:
    """Avisa al procesador de que hay ítems nuevos, sin retener la ruta pública: una conexión propia
    al broker que no reintenta ni espera más de `BROKER_WAIT`. Si falla, el barrido de beat lo
    recoge igual; nunca estropea la respuesta a Meta. Como mucho uno por segundo y proceso: cada
    aviso abre una conexión (con el broker caído, espera hasta `BROKER_WAIT`)."""
    global _last_wake
    now = _now()
    if now - _last_wake < WAKE_EVERY:
        return
    _last_wake = now
    from apps.conversations.tasks import process_webhook_ingress

    try:
        broker = process_webhook_ingress.app.connection_for_write(
            connect_timeout=BROKER_WAIT, transport_options=_NO_WAIT
        )
        with broker:
            process_webhook_ingress.apply_async(expires=60, retry=False, connection=broker)
    except Exception:
        logger.warning("meta.webhook.wake_failed")


def route(item: Claimed) -> tuple[str, UUID | None, UUID | None, str | None]:
    """A dónde va un ítem: (estado, organización, cuenta, motivo). La organización es la de la
    cuenta registrada, nunca una del payload; el WABA del evento tiene que ser el de la cuenta."""
    if item.platform != "WHATSAPP":
        return _route_social(item)
    if item.kind == "account":
        return _route_account(item)
    if item.phone_number_id is None:
        return "IGNORED", None, None, "NO_NUMBER"  # cuenta y plantillas: F7-10 y F7-11
    found = resolve("WHATSAPP", item.phone_number_id)
    if found is None:
        return "IGNORED", None, None, "UNKNOWN_NUMBER"
    organization_id, account_id = found
    context = TenantContext(organization_id, "webhook", actor_type=ActorType.INTEGRATION)
    with tenant_scope(context):
        account = ChannelAccount.objects.filter(pk=account_id).first()
        if account is None or account.external_parent_id != item.waba_id:
            logger.warning("meta.webhook.waba_mismatch", channel_account_id=str(account_id))
            return "IGNORED", None, None, "WABA_MISMATCH"
        if item.kind in COEXISTENCE and account.connection_mode != "COEXISTENCE":
            logger.warning("meta.webhook.not_coexistence", channel_account_id=str(account_id))
            return "IGNORED", None, None, "NOT_COEXISTENCE"
        seen(context, account)
        if item.kind == contacts_sync.KIND:  # F7-13i: la libreta, solo si se pidió
            status, reason = contacts_sync.receive(context, account_id, item.payload,
                                                   item.attempts)  # fmt: skip
            return (status, None, None, reason) if status == "FAILED" else (
                status, organization_id, account_id, reason)  # fmt: skip
        if item.kind == "echo":  # F7-13g: lo enviado desde el teléfono
            try:
                race = item.attempts <= ECHO_RACE_ATTEMPTS
                if reason := inbound.receive_echo(context, account, item.payload, race=race):
                    return "IGNORED", organization_id, account_id, reason
            except inbound.Deferred as wait:  # `NO_PROCESSOR` no gasta intentos
                return "FAILED", None, None, wait.reason
        if item.kind == "message" and (reason := inbound.receive(context, account, item.payload)):
            return "IGNORED", organization_id, account_id, reason
        if item.kind == "status":
            try:
                if reason := delivery.apply(context, account, item.payload):
                    return "IGNORED", organization_id, account_id, reason
            except delivery.NotYet:  # `seen` vale; el reintento cubre solo la carrera con el envío
                if item.attempts >= UNKNOWN_AFTER:  # un mensaje que no salió por el CRM: se cierra
                    logger.info("meta.webhook.status_unknown_message")  # y su payload se vacía
                    return "IGNORED", organization_id, account_id, "UNKNOWN_MESSAGE"
                return "FAILED", None, None, "MESSAGE_NOT_FOUND"
    if item.kind in history.KINDS:  # F7-13j: fuera de este scope (una transacción por hilo)
        status, reason = history.receive(context, account_id, item.kind, item.payload,
                                         item.attempts)  # fmt: skip
        if status == "FAILED":
            return status, None, None, reason
        return status, organization_id, account_id, reason
    return "PROCESSED", organization_id, account_id, None


def _route_account(item: Claimed) -> tuple[str, UUID | None, UUID | None, str | None]:
    """Un `account_update` de la coexistencia (F7-13f): sin número, por el WABA del evento. Solo
    si el WABA es de una sola organización, y solo sus cuentas vivas en coexistencia de ese WABA,
    leídas en su tenant; ningún dato del evento elige la organización ni la cuenta."""
    found = resolve_parent(item.waba_id or "")
    organizations = {organization for organization, _ in found}
    # Un WABA en dos organizaciones no debería existir (alerta); más de `PARENT_MAX` cuentas es una
    # lista truncada: no se sabe si hay otra organización, así que tampoco se elige.
    if len(organizations) != 1 or len(found) > PARENT_MAX:
        if organizations:
            logger.error("meta.webhook.waba_ambiguous", organizations=len(organizations))
        return "IGNORED", None, None, "WABA_AMBIGUOUS" if organizations else "UNKNOWN_WABA"
    (organization_id,) = organizations
    context = TenantContext(organization_id, "webhook", actor_type=ActorType.INTEGRATION)
    value = item.payload.get("value")
    event = value.get("event") if isinstance(value, dict) else None
    with tenant_scope(context):
        live = ChannelAccount.objects.filter(
            pk__in=[account for _, account in found], platform="WHATSAPP", deleted_at__isnull=True,
            external_parent_id=item.waba_id, connection_mode="COEXISTENCE",
        )  # fmt: skip
        ids = sorted(live.values_list("pk", flat=True))
        if not ids:
            logger.warning("meta.webhook.not_coexistence", channel_account_id=str(found[0][1]))
            return "IGNORED", None, None, "NOT_COEXISTENCE"
        for account_id in ids:
            accounts.app_event(context, channel_account_id=account_id, event=str(event))
    return "PROCESSED", organization_id, ids[0], None


def _route_social(item: Claimed) -> tuple[str, UUID | None, UUID | None, str | None]:
    """Instagram o Messenger: la cuenta viva de ese `entry.id`; la cuenta que nombra el evento (el
    destinatario, o el remitente en un eco) tiene que ser esa misma, o no se escribe nada."""
    if item.routing_id is None or not re.fullmatch(META_ID, item.routing_id):
        return "IGNORED", None, None, "UNKNOWN_ACCOUNT"  # el resolver lanzaría: ni se le pregunta
    if (found := resolve_social(item.platform, item.routing_id)) is None:
        return "IGNORED", None, None, "UNKNOWN_ACCOUNT"
    organization_id, account_id = found
    context = TenantContext(organization_id, "webhook", actor_type=ActorType.INTEGRATION)
    message = item.payload.get("message")
    echo = isinstance(message, dict) and message.get("is_echo") is True
    named = item.payload.get("sender" if echo else "recipient")
    with tenant_scope(context):
        live = ChannelAccount.objects.filter(pk=account_id, deleted_at__isnull=True)
        account = live.filter(platform=item.platform, external_account_id=item.routing_id).first()
        if account is None or not isinstance(named, dict) or named.get("id") != item.routing_id:
            logger.warning("meta.webhook.account_mismatch", channel_account_id=str(account_id))
            return "IGNORED", None, None, "ACCOUNT_MISMATCH"
        seen(context, account)
        try:  # un eco, un leído o una entrega: su saliente (F7b-05c); lo demás, el entrante
            outgoing = echo or item.kind == "status"
            if reason := (
                delivery.social(context, account, item.payload)
                if outgoing
                else inbound.receive_social(context, account, item.kind, item.payload)
            ):
                return "IGNORED", organization_id, account_id, reason
        except delivery.NotYet as wait:  # como un estado de WhatsApp: espera y luego se cierra
            if item.attempts >= UNKNOWN_AFTER:
                logger.info("meta.webhook.status_unknown_message", reason=wait.closing)
                return "IGNORED", organization_id, account_id, wait.closing
            return "FAILED", None, None, "MESSAGE_NOT_FOUND"
    return "PROCESSED", organization_id, account_id, None


def seen(ctx: TenantContext, account: ChannelAccount) -> None:
    """El primer evento firmado enrutado a una cuenta `PENDING` es la señal de «webhook visto»
    (ADR-029 §2): limpia `WEBHOOK_NOT_SEEN` y, solo si ya no queda otro detalle y la cuenta tiene
    credencial y comprobación de salud (`connected_ck`), pasa a `CONNECTED`. Si no, sigue `PENDING`
    (la comprobación de salud es de F7-06). `DISCONNECTED` y `ERROR` no cambian."""
    if account.status != "PENDING":
        return
    # Varios primeros eventos a la vez: se relee bajo el bloqueo de la fila y solo el primero cambia
    # la cuenta y la audita (los demás ya la ven distinta).
    account = ChannelAccount.objects.select_for_update(no_key=True).get(pk=account.pk)
    if account.status != "PENDING":
        return
    before = (account.status, account.status_detail)
    # Un evento firmado de la página también prueba que la app volvió a estar suscrita (F7b-06g).
    if account.status_detail in ("WEBHOOK_NOT_SEEN", "PAGE_NOT_SUBSCRIBED"):
        account.status_detail = None
    ready = account.credential_id is not None and account.last_healthcheck_at is not None
    if account.status_detail is None and ready:
        account.status = "CONNECTED"
    if before == (account.status, account.status_detail):
        return
    account.version += 1
    account.save(update_fields=["status", "status_detail", "version", "updated_at"])
    change = {"status": [before[0], account.status], "status_detail": [before[1], None]}
    record(ctx, "channel_account.seen", Entity("channel_account", account.pk), change)


def handle(item: Claimed) -> str:
    try:
        status, organization_id, account_id, reason = route(item)
        return mark(item, status, organization_id, account_id, reason) or "LOST"
    except inbound.Throttled:  # el tope de contactos nuevos: no se pierde, se reintenta con espera
        logger.warning("meta.webhook.contact_cap", phone_number_id=item.phone_number_id)
        return mark(item, "FAILED", reason="RATE_LIMITED") or "LOST"
    except Exception as error:  # el motivo es un código: nada del error ni del payload
        logger.error("meta.webhook.process_failed", error=type(error).__name__)
        try:
            return mark(item, "FAILED", reason="ERROR") or "LOST"
        except Exception:
            logger.error("meta.webhook.mark_failed")  # el reclamo caduca y se reintenta
            return "LOST"


def process(batch_size: int = 50, rounds: int = 10, history: bool | None = None) -> dict[str, int]:
    """Reclama lotes y los enruta hasta vaciar lo pendiente (o `rounds` lotes). Devuelve cuántos
    quedaron en cada estado. Dos procesos a la vez no reclaman el mismo ítem. `history`: la cola
    (`claim`)."""
    done: Counter[str] = Counter()
    for _ in range(rounds):
        batch = claim(batch_size, history=history)
        done.update(handle(item) for item in batch)
        if len(batch) < batch_size:
            break
    return dict(done)
