"""Tareas del Inbox (F6-04b, F7-05b): la salida de los mensajes en cola y el barredor de los que
se quedan.

`message.queued` (outbox, F6-04a) trae el id del mensaje. El despachador **reclama** el mensaje
(`QUEUED` → `SENDING`), llama al canal **fuera de toda transacción** y cierra el resultado en otra
(ADR-029 §6): `dispatch_message` es una tarea de plataforma con un `tenant_scope` por paso. Un fallo
pasajero (seguro que no llegó) devuelve el reclamo y reintenta con espera creciente; al agotarse
queda `FAILED` (`RETRIES_EXHAUSTED`). Un resultado ambiguo no se reenvía: sigue `SENDING`. Ningún
registro lleva el texto. `publish_realtime` (F6-07a): tipo e ids al WebSocket del Inbox.
`fetch_profile` (F7b-04c): el nombre del cliente de Instagram tras su primer mensaje.
"""

import datetime as dt
import time
from collections import Counter
from collections.abc import Callable
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db import connection
from django.db.models import Q
from django.utils import timezone

from apps.access.selectors import holders
from apps.conversations import (
    accounts,
    commands,
    credentials,
    discovery,
    expiry,
    graph,
    ingest_alerts,
    ingress,
    media,
    profiles,
    realtime,
    retention,
    scan,
    syncs,
)
from apps.conversations.channels import (
    AmbiguousChannelError,
    ChannelAdapter,
    SendResult,
    TemporaryChannelError,
    UnknownPlatform,
    adapter_for,
)
from apps.conversations.models import ChannelAccount, Credential, Message
from apps.organizations.models import Organization
from core import mail, sealed
from core.observability.logging import get_logger
from core.outbox import subscribe
from core.outbox.models import OutboxEvent
from core.tenancy.celery import platform_task, tenant_task
from core.tenancy.context import TenantContext, require
from core.tenancy.resolution import ACCESSIBLE_STATUSES
from core.tenancy.scope import tenant_scope

logger = get_logger(__name__)
MAX_RETRIES = 5
BACKOFF_SECONDS, BACKOFF_MAX = 30, 600
REALTIME_RETRIES = 3
HEALTH_PASS_SECONDS = 120  # lo máximo que una pasada de la comprobación de salud retiene un worker
REQUEUE_WAIT = 120  # segundos: lo que el barredor de la cola deja pasar antes de repetir un mensaje
MEDIA_GIVE_UP = 3  # fallos inesperados seguidos de `fetch_media` antes de dejarlo al barredor
MEDIA_SWEEP_BATCH = 100  # adjuntos varados por organización y pasada
MEDIA_SWEEP_SECONDS = 50.0  # lo máximo que una pasada del barredor de medios ocupa un worker
PROFILE_RETRIES = 3  # reintentos de la lectura del perfil de Instagram si Meta no contesta
PROFILE_QUIET = ("OK", "KEPT", "SKIPPED")  # lo demás alerta (sin el token ni el perfil)


def deliver(
    task: Any, organization_id: UUID, message_id: UUID,
    resolve: Callable[[str], ChannelAdapter] = adapter_for,
) -> None:  # fmt: skip
    """Despacha un mensaje: reclamar, llamar al canal sin transacción y cerrar el resultado."""
    ctx = TenantContext(organization_id, "celery")
    with tenant_scope(ctx):
        claim = commands.claim_outbound(ctx, message_id=message_id)
    if claim is None:  # ya salió, otro lo reclama, o la política lo falló
        return
    try:
        result = resolve(claim.platform).send(claim)
    except UnknownPlatform:
        result = SendResult(False, reason="CHANNEL_UNAVAILABLE")
    except AmbiguousChannelError:  # pudo llegar: no se reenvía; sigue `SENDING`
        return
    except TemporaryChannelError as error:  # seguro que no llegó: se devuelve y se reintenta
        countdown = min(BACKOFF_SECONDS * 2**task.request.retries, BACKOFF_MAX)
        with tenant_scope(ctx):
            wait = dt.timedelta(seconds=countdown)
            attempts = commands.release_outbound(ctx, message_id=message_id, wait=wait)
            if attempts is None:  # F7b-18: el plazo ya lo cerró (no se reintenta un `FAILED`)
                late = SendResult(False, reason="RETRIES_EXHAUSTED", detail=error.detail)
                commands.settle_outbound(ctx, message_id=message_id, result=late)  # no salió
                return
            if task.request.retries >= MAX_RETRIES or attempts > MAX_RETRIES:
                logger.warning("inbox.dispatch_gave_up", message_id=str(message_id))
                commands.fail_queued(  # F7b-17: con el código de Meta del último límite
                    ctx, message_id=message_id, reason="RETRIES_EXHAUSTED", detail=error.detail
                )
                return
        raise task.retry(exc=error, countdown=countdown, max_retries=MAX_RETRIES) from None
    with tenant_scope(ctx):  # también corrige un `PROVIDER_UNKNOWN` del plazo (F7b-18)
        commands.settle_outbound(ctx, message_id=message_id, result=result)
    # Los efectos sobre la cuenta, una vez: `accounts` solo cambia una cuenta que aún estaba viva;
    # el token y la calidad, solo si la credencial del envío sigue siendo la suya (¿se rotó?
    # F7b-19). Los mensajes apagados no: la rotación no lee esa opción de Instagram.
    used = claim.credential.pk if claim.credential else None
    if result.reason == "TOKEN_INVALID":  # Meta no acepta el token: la cuenta deja de enviar
        with tenant_scope(ctx):
            accounts.mark_token_invalid(
                ctx, channel_account_id=claim.account_id, credential_id=used
            )
    elif result.reason == "QUALITY_BLOCKED":  # F7b-15: como el mismo código por el webhook
        with tenant_scope(ctx):
            accounts.mark_degraded(ctx, channel_account_id=claim.account_id, credential_id=used)
    elif result.reason == "MESSAGES_ACCESS_OFF":  # Instagram: el titular apagó los mensajes
        with tenant_scope(ctx):
            accounts.mark_messages_access_off(ctx, channel_account_id=claim.account_id)


@subscribe("message.queued")
@tenant_task(name="conversations.dispatch_event", bind=True, ignore_result=True, acks_late=True)
def dispatch_event(task: Any, event_id: str) -> None:
    """Handler del outbox: el evento (de esta organización) dice qué mensaje salir. No despacha
    aquí, dentro de su transacción: encola `dispatch_message`."""
    event = OutboxEvent.objects.filter(id=event_id, event_type="message.queued").first()
    if event is not None:
        ids = {
            "message_id": str(event.aggregate_id),
            "organization_id": str(require().organization_id),
        }
        dispatch_message.apply_async(kwargs=ids)


@subscribe(*realtime.EVENTS)
@tenant_task(name="conversations.publish_realtime", bind=True, ignore_result=True, acks_late=True)
def publish_realtime(task: Any, event_id: str) -> None:
    """Handler del outbox para el WebSocket del Inbox (F6-07a): reenvía solo tipo e ids. Sin Redis
    reintenta y luego descarta (el cliente se pone al día al reconectar)."""
    event = OutboxEvent.objects.filter(id=event_id).first()
    if event is None:
        return
    stamp = event.occurred_at.isoformat()
    message = realtime.outgoing(event.event_type, event.aggregate_id, event.payload, stamp)
    if message is None:
        return
    try:
        sent = realtime.publish(require().organization_id, message)
    except Exception as error:  # noqa: BLE001 — Redis caído: se reintenta; nunca se registra el evento
        if task.request.retries >= REALTIME_RETRIES:
            logger.warning("inbox.realtime_dropped", error=type(error).__name__)
            return
        raise task.retry(countdown=2**task.request.retries, max_retries=REALTIME_RETRIES) from None
    if not sent:
        logger.warning("inbox.realtime_no_layer")


@subscribe("message_attachment.pending")
@tenant_task(name="conversations.media_event", bind=True, ignore_result=True, acks_late=True)
def media_event(task: Any, event_id: str) -> None:
    """Handler del outbox: encola la descarga del adjunto (F7-09a1c) en la cola `media`."""
    event = OutboxEvent.objects.filter(id=event_id, event_type="message_attachment.pending").first()
    if event is not None:
        ids = {
            "attachment_id": str(event.aggregate_id),
            "organization_id": str(require().organization_id),
        }
        fetch_media.apply_async(kwargs=ids)


def _count(failures: Any) -> int:
    """Los fallos que trae el mensaje, entre 0 y `MEDIA_GIVE_UP`; uno inválido vale el tope."""
    try:
        return max(0, min(int(failures), MEDIA_GIVE_UP))
    except TypeError, ValueError, OverflowError:
        return MEDIA_GIVE_UP


@platform_task(name="conversations.fetch_media", bind=True, ignore_result=True, acks_late=True)
def fetch_media(task: Any, attachment_id: str, organization_id: str, failures: int = 0) -> None:
    """Un intento de descarga de un adjunto (`media.fetch`); vuelve cuando hay que esperar (como
    mucho `media.MAX_COUNTDOWN`). Un fallo inesperado (sin su texto) deja el reclamo hasta
    que vence su plazo y la tarea vuelve después, hasta `MEDIA_GIVE_UP` seguidos: luego lo recoge
    el barredor (`sweep_media`)."""
    kwargs: dict[str, Any] = {"attachment_id": attachment_id, "organization_id": organization_id}
    try:
        outcome, wait = media.fetch(UUID(organization_id), UUID(attachment_id))
        failures = 0
    except Exception as error:  # noqa: BLE001 — solo la clase: el texto puede llevar la URL
        outcome, failures = type(error).__name__, _count(failures) + 1
        wait = int(media.LEASE.total_seconds()) + 1 if failures < MEDIA_GIVE_UP else None
        if wait is None:
            logger.error("media.fetch_gave_up", attachment_id=attachment_id, error=outcome)
    logger.info("media.fetch", attachment_id=attachment_id, outcome=outcome)
    if wait is not None:
        again = kwargs | ({"failures": failures} if failures else {})
        fetch_media.apply_async(kwargs=again, countdown=wait)


@subscribe("file.stored")
@tenant_task(name="conversations.scan_event", bind=True, ignore_result=True, acks_late=True)
def scan_event(task: Any, event_id: str) -> None:
    """Handler del outbox: encola el antivirus del archivo recién descargado (F7-15)."""
    event = OutboxEvent.objects.filter(id=event_id, event_type="file.stored").first()
    if event is not None:
        ids = {
            "file_id": str(event.aggregate_id),
            "organization_id": str(require().organization_id),
        }
        scan_media.apply_async(kwargs=ids)


@platform_task(name="conversations.scan_media", bind=True, ignore_result=True, acks_late=True)
def scan_media(task: Any, file_id: str, organization_id: str, attempt: int = 1) -> None:
    """Un intento de antivirus (`scan.scan`); sin veredicto vuelve con espera hasta
    `scan.MAX_ATTEMPTS` y luego queda `ERROR`. Un fallo inesperado lo recoge el barredor."""
    try:
        attempt = max(1, min(int(attempt), scan.MAX_ATTEMPTS))
    except TypeError, ValueError, OverflowError:
        attempt = scan.MAX_ATTEMPTS
    outcome, wait = scan.scan(UUID(organization_id), UUID(file_id), attempt)
    logger.info("media.scan", file_id=file_id, outcome=outcome, attempt=attempt)
    if wait is not None:
        again = {"file_id": file_id, "organization_id": organization_id, "attempt": attempt + 1}
        scan_media.apply_async(kwargs=again, countdown=wait)


@platform_task(name="conversations.sweep_media", ignore_result=True)
def sweep_media(batch_size: int = MEDIA_SWEEP_BATCH) -> dict[str, int]:
    """Vuelve a encolar los adjuntos varados (`media.stranded`: una tarea perdida, un encolado que
    falló, un tope de fallos) y los antivirus sin tarea viva (`scan.stale`) de cada organización
    activa, leída de `organizations`; cada una en su `tenant_scope`. Un fallo en una no detiene las
    demás. Registros: ids y contadores."""
    done: Counter[str] = Counter(organizations=0, requeued=0, scans=0, failed=0)
    started = time.monotonic()
    found = Organization.objects.filter(status__in=ACCESSIBLE_STATUSES).order_by("pk")
    for organization_id in list(found.values_list("pk", flat=True)):
        if time.monotonic() - started > MEDIA_SWEEP_SECONDS:
            break  # el resto, en la siguiente pasada
        done["organizations"] += 1
        try:
            ctx = TenantContext(organization_id, "celery")
            size = max(1, min(int(batch_size), MEDIA_SWEEP_BATCH))
            with tenant_scope(ctx):
                ids, unscanned = media.stranded(ctx, size), scan.stale(ctx, size)
            for pk in unscanned:  # F7-15: un `PENDING` sin antivirus en marcha
                scan_media.apply_async(
                    kwargs={"file_id": str(pk), "organization_id": str(organization_id)}
                )
                done["scans"] += 1
            for pk in ids:
                # tras la marca de `stranded`: antes, con el tope lleno, se tomaría por un duplicado
                fetch_media.apply_async(
                    kwargs={"attachment_id": str(pk), "organization_id": str(organization_id)},
                    countdown=media.BUSY_WAIT,
                )
                done["requeued"] += 1
        except Exception as error:  # noqa: BLE001 — una organización no detiene a las demás
            logger.error("media.sweep_failed", organization_id=str(organization_id),
                         error=type(error).__name__)  # fmt: skip
            done["failed"] += 1
    logger.info("media.swept", **done)
    return dict(done)


@subscribe("contact_identity.created")
@tenant_task(name="conversations.profile_event", bind=True, ignore_result=True, acks_late=True)
def profile_event(task: Any, event_id: str) -> None:
    """Handler del outbox: encola la lectura del nombre del cliente de Instagram (D-F7b-06)."""
    event = OutboxEvent.objects.filter(id=event_id, event_type="contact_identity.created").first()
    if event is not None:
        ids = {
            "identity_id": str(event.aggregate_id),
            "organization_id": str(require().organization_id),
        }
        fetch_profile.apply_async(kwargs=ids)


def read_profile(organization_id: UUID, identity_id: UUID) -> str:
    """Lee `name` y `username` del cliente con el token de la página **sin transacción** (abierto
    solo durante la llamada) y los aplica en otro scope (`profiles.apply_profile`). Todo dentro del
    scope de `organization_id`: una identidad de otra organización no existe. Un rechazo no cambia
    el nombre y alerta; un `190` deja además la cuenta en `ERROR` (`TOKEN_INVALID`, F7b-05a), solo
    si ese token sigue siendo el de la cuenta.
    `GraphUnavailable` si vale reintentar."""
    ctx = TenantContext(organization_id, "celery")
    with tenant_scope(ctx):
        target = profiles.profile_target(ctx, identity_id=identity_id)
    if target is None:
        return "SKIPPED"
    customer, credential = target
    try:
        token = credentials.open_token(credential)
        try:
            found = graph.profile(token, customer)
        finally:
            del token
    except sealed.SealError:
        return "UNREADABLE"
    except graph.TokenRejected:  # la cuenta de la credencial, en el scope de esta organización
        _reject(ctx, credential.owner_id, credential)
        return "TOKEN_INVALID"
    except graph.GraphRejected:  # el cliente ya no existe o no se deja leer: queda el nombre fijo
        return "REJECTED"
    except graph.ChannelNotEnabled, ValueError:
        return "SKIPPED"
    with tenant_scope(ctx):
        return profiles.apply_profile(ctx, identity_id=identity_id, profile=found)


@platform_task(name="conversations.fetch_profile", bind=True, ignore_result=True, acks_late=True)
def fetch_profile(task: Any, identity_id: str, organization_id: str) -> None:
    """`read_profile` con `PROFILE_RETRIES` reintentos acotados si Meta no contesta (límite de
    tasa, 5xx, red). Registra ids y el resultado; nunca el token, el IGSID ni el perfil."""
    try:
        outcome = read_profile(UUID(organization_id), UUID(identity_id))
    except graph.GraphUnavailable:
        retries = task.request.retries
        if retries < PROFILE_RETRIES:
            countdown = min(BACKOFF_SECONDS * 2**retries, BACKOFF_MAX)
            raise task.retry(countdown=countdown, max_retries=PROFILE_RETRIES) from None
        outcome = "UNAVAILABLE"
    log = logger.info if outcome in PROFILE_QUIET else logger.error
    log("contact.profile", contact_identity_id=identity_id, outcome=outcome)


@platform_task(name="conversations.dispatch_message", bind=True, ignore_result=True, acks_late=True)
def dispatch_message(task: Any, message_id: str, organization_id: str) -> None:
    """Despacha un mensaje por su id y su organización (las pone quien encola: el handler o el
    barredor); cada paso abre su `tenant_scope`, así que uno de otra organización no existe."""
    deliver(task, UUID(organization_id), UUID(message_id))


def queued_organizations(before: dt.datetime, limit: int) -> list[UUID]:
    """Las organizaciones con un `QUEUED` de antes de `before`, la más antigua primero (F7-13d25:
    la función solo dice quién tiene alguno; la fecha se mira en el scope de cada una)."""
    return discovery.organizations("messages_queued_open", discovery.QUEUED_DUE, before, limit)


@platform_task(name="conversations.sweep_queued", ignore_result=True)
def sweep_queued(batch_size: int = 100, max_orgs: int = 50) -> int:
    """Vuelve a encolar los mensajes `QUEUED` de hace más de `INBOX_SWEEP_AFTER_MINUTES`: los
    eventos anteriores a F6-04b se marcaron publicados sin suscriptores, y un handler puede caer
    tras publicar. No reencola lo que aún espera su `not_before` (un «demasiado rápido» no se
    amplifica) y, con más de `INBOX_GIVE_UP_AFTER_MINUTES` de antigüedad o más de `MAX_RETRIES`
    intentos devueltos, deja de reintentar: queda `FAILED` (`RETRIES_EXHAUSTED`). Un pie retenido
    (MEDIA-07b) nunca se reencola: solo se cierra así, pasado el plazo. Descubre las
    organizaciones con una función SECURITY DEFINER (solo ids) y lee los mensajes en el scope de
    cada una."""
    now = timezone.now()
    before = now - dt.timedelta(minutes=settings.INBOX_SWEEP_AFTER_MINUTES)
    give_up = now - dt.timedelta(minutes=settings.INBOX_GIVE_UP_AFTER_MINUTES)
    requeued = 0
    for organization_id in queued_organizations(before, max_orgs):
        tenant = TenantContext(organization_id, "celery")
        with tenant_scope(tenant):
            found = Message.objects.filter(
                direction="OUTBOUND", delivery_status="QUEUED", created_at__lt=before
            ).order_by("id")
            spent = Q(created_at__lt=give_up) | Q(dispatch_attempts__gt=MAX_RETRIES)
            ready = Q(not_before__isnull=True) | Q(not_before__lte=now)
            fresh = found.exclude(spent).filter(ready, commands.UNHELD).values_list("pk", flat=True)
            ids = list(fresh[:batch_size])
            gone = list(found.filter(spent).values_list("pk", flat=True)[:batch_size])
            # no se vuelve a reencolar antes de `REQUEUE_WAIT`, y el despacho espera lo mismo
            wait = dt.timedelta(seconds=REQUEUE_WAIT)
            Message.objects.filter(pk__in=ids).update(not_before=now + wait)
        for message_id in gone:  # F7b-14: cada fallo bloquea su conversación; uno por transacción
            with tenant_scope(tenant):
                commands.fail_queued(tenant, message_id=message_id, reason="RETRIES_EXHAUSTED")
        for message_id in ids:
            dispatch_message.apply_async(
                kwargs={"message_id": str(message_id), "organization_id": str(organization_id)},
                countdown=REQUEUE_WAIT + 1,
            )
        requeued += len(ids)
    return requeued


def sending_organizations(before: dt.datetime, limit: int) -> list[UUID]:
    """Las organizaciones con un `SENDING` desde `before` o antes, la más antigua primero (F7-13d25,
    como `queued_organizations`)."""
    return discovery.organizations("messages_sending_open", discovery.SENDING_DUE, before, limit)


@platform_task(name="conversations.sweep_sending", ignore_result=True)
def sweep_sending(batch_size: int = 100, max_orgs: int = 50) -> int:
    """Cierra como `FAILED` (`PROVIDER_UNKNOWN`) los `SENDING` con `sending_at` a
    `INBOX_SENDING_DEADLINE_MINUTES` o más: un resultado ambiguo (tiempo agotado, corte, 5xx) o un
    proceso que cayó tras reclamar. **Nunca reenvía**: pudo haber salido, y la persona decide con el
    riesgo de un duplicado a la vista. Descubre las organizaciones con una función SECURITY DEFINER
    (solo ids) y cierra cada mensaje en el scope de la suya."""
    before = timezone.now() - dt.timedelta(minutes=settings.INBOX_SENDING_DEADLINE_MINUTES)
    closed = 0
    for organization_id in sending_organizations(before, max_orgs):
        tenant = TenantContext(organization_id, "celery")
        with tenant_scope(tenant):
            stuck = Message.objects.filter(
                direction="OUTBOUND", delivery_status="SENDING", sending_at__lte=before
            ).order_by("sending_at", "id")
            for message_id in list(stuck.values_list("pk", flat=True)[:batch_size]):
                done = commands.fail_sending(
                    tenant, message_id=message_id, reason="PROVIDER_UNKNOWN"
                )
                closed += done is not None
    return closed


def health_due(before: dt.datetime, limit: int) -> list[tuple[UUID, UUID]]:
    return discovery.health_due(before, limit)  # F7-13d25: la fecha, en el scope de cada una


def _reject(ctx: TenantContext, account_id: UUID, credential: Credential) -> str:
    with tenant_scope(ctx):  # solo si la credencial comprobada sigue siendo la de la cuenta
        accounts.mark_token_invalid(ctx, channel_account_id=account_id, credential_id=credential.pk)
    return "REJECTED"


def check_account(organization_id: UUID, account_id: UUID) -> str:
    """Comprueba una cuenta con la Graph API (ADR-029 §12): lee en su scope, llama **sin
    transacción** con el token abierto solo durante la llamada y guarda en otro scope. Meta que
    rechaza el token deja la cuenta en `ERROR`; Meta caída no cambia nada. En Messenger e Instagram
    (F7b-06g) lee las apps suscritas de la página: solo un `190` es un token rechazado; otro rechazo
    (sin rol en la página) no cambia el estado y solo guarda la hora (`KEPT`). Una cuenta de la
    coexistencia que Meta dice claramente fuera de la app queda `DEGRADED` (`APP_LEFT`, F7-13d5);
    otro rechazo de esa lectura que no sea del token no cambia nada (`APP_UNKNOWN`). En
    `APP_DISCONNECTED` es la confirmación (ADR-032 §3, F7-13d8): solo un `is_on_biz_app: false`
    explícito o un `190` la desconectan y avisan (`APP_GONE`); un campo que falta es
    `UNAVAILABLE` y otro rechazo, `APP_UNKNOWN`, sin cambios. Devuelve un resultado corto (`OK`,
    `REJECTED`, `KEPT`, `UNAVAILABLE`, `SKIPPED`, `APP_LEFT`, `APP_UNKNOWN`, `APP_GONE`)."""
    ctx = TenantContext(organization_id, "celery")
    with tenant_scope(ctx):
        syncs.close_stale(ctx, account_id)  # F7-13d2/d6: lo vencido, como `close_stale_syncs`
        target = accounts.health_target(ctx, channel_account_id=account_id)
    if target is None:
        return "SKIPPED"
    platform, parent, number, credential, app, coexistence = target
    whatsapp, result, asking = platform == "WHATSAPP", "OK", False
    try:
        token = credentials.open_token(credential)
        try:
            if whatsapp:
                seen = graph.phone_number(token, parent, number)
                asking = app or coexistence  # ¿sigue en la coexistencia? (F7-13f, F7-13d5)
                if asking:  # solo un «no» explícito es un «no» (F7-13d8, también al confirmar)
                    graph.business_app(token, number, definite=True)
            else:
                subscribed = graph.subscription(token, parent)
        finally:
            del token
    except sealed.SealError:
        if not sealed.has_key(credential.key_version):
            # La clave de esa versión no está en este despliegue: es de la configuración, no del
            # token. No pone la cuenta en `ERROR` (un despliegue sin la clave vieja las pondría
            # todas); se reintenta cuando la clave vuelva.
            logger.error("channel.healthcheck_key_missing", key_version=credential.key_version)
            return "UNAVAILABLE"
        return _reject(ctx, account_id, credential)
    except graph.GraphRejected as error:  # el token ya no abre ese número (o esa página: un 190)
        if app:  # ¿confirma Meta la desconexión desde el teléfono? (ADR-032 §3)
            if not isinstance(error, (graph.NotOnBusinessApp, graph.TokenRejected)):
                return "APP_UNKNOWN"  # otro rechazo no confirma nada: la cuenta sigue igual
            with tenant_scope(ctx):
                gone = accounts.app_gone(ctx, channel_account_id=account_id,
                                         credential_id=credential.pk)  # fmt: skip
            if gone:
                _tell_app_gone(ctx, account_id)
            return "APP_GONE"
        if asking and not isinstance(error, graph.TokenRejected):  # F7-13d5: solo un «no» claro
            if not isinstance(error, graph.NotOnBusinessApp):
                return "APP_UNKNOWN"  # p. ej., un campo que esta versión de Graph ya no tiene
            with tenant_scope(ctx):  # se degrada; solo `confirm_app` la desconecta
                accounts.app_left(ctx, channel_account_id=account_id, credential_id=credential.pk)
            return "APP_LEFT"
        if whatsapp or isinstance(error, graph.TokenRejected):
            return _reject(ctx, account_id, credential)
        subscribed, result = None, "KEPT"
    except graph.GraphUnavailable, graph.ChannelNotEnabled:
        return "UNAVAILABLE"  # Meta caída: no cambia nada y se reintenta en la siguiente pasada
    if not whatsapp:
        with tenant_scope(ctx):
            accounts.apply_subscription(
                ctx, channel_account_id=account_id, credential_id=credential.pk,
                subscribed=subscribed,
            )  # fmt: skip
        return result
    with tenant_scope(ctx):
        accounts.apply_health(  # solo si la credencial comprobada sigue siendo la suya (F7b-20)
            ctx, channel_account_id=account_id, credential_id=credential.pk,
            quality=seen["quality_rating"], tier=seen["messaging_limit_tier"], app=app,
        )  # fmt: skip
    return "OK"


APP_EVENTS = ("channel_account.app_disconnected", "channel_account.app_reconnecting")
APP_SUBJECT = "Un número de WhatsApp del CRM se desconectó desde el teléfono"
APP_BODY = (
    "Hola:\n\nLa cuenta de WhatsApp «{account}» se desconectó desde la app WhatsApp Business del "
    "teléfono y Meta lo confirmó. El CRM ya no recibe ni envía mensajes por ella hasta que se "
    "vuelva a conectar.\n\n{link}\n\nRecibes este correo porque gestionas los canales de esta "
    "organización.\n"
)


def _tell_app_gone(ctx: TenantContext, account_id: UUID) -> None:
    """La alerta de operaciones (solo ids) y el correo a quien tiene `channels.manage`."""
    logger.error("channel.alert.app_disconnected", organization_id=str(ctx.organization_id),
                 channel_account_id=str(account_id))  # fmt: skip
    with tenant_scope(ctx):
        name = ChannelAccount.objects.filter(pk=account_id).values_list("name", flat=True).first()
        slug = Organization.objects.filter(pk=ctx.organization_id).values_list("slug", flat=True)
        to = [email for _, email in holders(ctx, "channels.manage") if mail.deliverable(email)]
        link = settings.APP_ORIGIN + expiry.LINK_PATH.format(slug=slug.first())
    if not settings.APP_ORIGIN or not mail.configured():
        return
    body = APP_BODY.format(account=name, link=link)
    for address in to:
        try:
            mail.send(
                mail.Message(to=address, subject=APP_SUBJECT, body=body, purpose="channel_app")
            )
        except mail.MailError, ValueError:  # solo el tipo; los demás siguen
            logger.warning("channel.app_mail_failed", channel_account_id=str(account_id))


@subscribe(*APP_EVENTS)
@tenant_task(name="conversations.app_event", bind=True, ignore_result=True, acks_late=True)
def app_event(task: Any, event_id: str) -> None:
    """Handler del outbox (F7-13f): un `account_update` de la coexistencia pide confirmar con la
    Graph API el estado de esa cuenta; encola `confirm_app`, fuera de esta transacción."""
    event = OutboxEvent.objects.filter(id=event_id, event_type__in=APP_EVENTS).first()
    if event is not None:
        ids = {"account_id": str(event.aggregate_id),
               "organization_id": str(require().organization_id)}  # fmt: skip
        confirm_app.apply_async(kwargs=ids)


@platform_task(name="conversations.confirm_app", bind=True, ignore_result=True, acks_late=True)
def confirm_app(task: Any, account_id: str, organization_id: str) -> None:
    """La comprobación de salud de esa cuenta (`check_account`, que con `APP_DISCONNECTED` lee
    también la app), con reintentos acotados si Meta no contesta; después, la de cada intervalo."""
    outcome = check_account(UUID(organization_id), UUID(account_id))
    retries = task.request.retries
    if outcome == "UNAVAILABLE" and retries < MAX_RETRIES:
        countdown = min(BACKOFF_SECONDS * 2**retries, BACKOFF_MAX)
        raise task.retry(countdown=countdown, max_retries=MAX_RETRIES)
    logger.info("channel.app_confirmed", channel_account_id=account_id, outcome=outcome)


@subscribe(syncs.WANTED)
@tenant_task(name="conversations.sync_event", bind=True, ignore_result=True, acks_late=True)
def sync_event(task: Any, event_id: str) -> None:
    """Handler del outbox (F7-13d2): una sincronización elegida en el alta. Encola `request_sync`,
    que llama a Meta fuera de esta transacción; sus argumentos salen del evento de esta
    organización, nunca de otra parte."""
    event = OutboxEvent.objects.filter(id=event_id, event_type=syncs.WANTED).first()
    if event is not None:
        ids = {"account_id": str(event.aggregate_id), "kind": event.payload["sync_type"],
               "requested_by": event.payload["requested_by"],
               "organization_id": str(require().organization_id)}  # fmt: skip
        request_sync.apply_async(kwargs=ids)


@platform_task(name="conversations.request_sync", bind=True, ignore_result=True, acks_late=True)
def request_sync(
    task: Any, account_id: str, organization_id: str, kind: str, requested_by: str
) -> None:
    """`syncs.request`: sin reintentos (Meta la admite una vez); otra entrega ve `REQUESTED` y no
    llama. Registra ids y un código corto."""
    outcome = syncs.request(UUID(organization_id), UUID(account_id), kind, UUID(requested_by))
    log = logger.info if outcome in ("REQUESTED", "SKIPPED") else logger.error
    log("channel.sync_request", channel_account_id=account_id, sync_type=kind, outcome=outcome)


@platform_task(name="conversations.close_stale_syncs", ignore_result=True)
def close_stale_syncs(limit: int = syncs.SWEEP_LIMIT) -> dict[str, int]:
    """F7-13d6 (#1364): cierra las sincronizaciones de la coexistencia vencidas de toda cuenta viva
    en coexistencia (también `ERROR` o `DISCONNECTED`, que la comprobación de salud no visita), con
    el canal encendido o apagado: nunca llama a Meta. Solo cifras en el registro."""
    return syncs.sweep(limit)


@platform_task(name="conversations.healthcheck_accounts", ignore_result=True)
def healthcheck_accounts(batch_size: int = 50) -> dict[str, int]:
    """Comprueba la salud de las cuentas de WhatsApp, Messenger e Instagram a las que les toca
    (sin comprobación desde `CHANNEL_HEALTH_INTERVAL_MINUTES`): descubre (organización, cuenta)
    con una función SECURITY DEFINER (solo ids) y trabaja en el scope de cada una. Un fallo en una
    cuenta no detiene las demás y solo se registra su tipo. Con el canal apagado no hace nada."""
    if not settings.META_ENABLED:
        return {}
    with connection.cursor() as cursor:  # F7b-06j: con la hora de la base, no la del worker
        minutes = settings.CHANNEL_HEALTH_INTERVAL_MINUTES
        cursor.execute("SELECT statement_timestamp() - make_interval(mins => %s)", [minutes])
        before = cursor.fetchone()[0]
    done: Counter[str] = Counter()
    started = time.monotonic()
    for organization_id, account_id in health_due(before, batch_size):
        if time.monotonic() - started > HEALTH_PASS_SECONDS:
            break  # con Meta lenta, una pasada no ocupa el worker más que esto: sigue la próxima
        try:
            outcome = check_account(organization_id, account_id)
        except Exception as error:  # una cuenta no detiene a las demás; nada del error ni del token
            logger.error("channel.healthcheck_failed", error=type(error).__name__)
            outcome = "ERROR"
        done[outcome] += 1
        if outcome in UNFINISHED:
            _attempted(organization_id, account_id)
    return dict(done)


# F7b-06h: lo que no guarda la hora de la comprobación. Sin el intento, esas cuentas seguirían al
# frente de la cola y dejarían sin turno a las demás. `REJECTED` no: ya deja la cuenta en `ERROR`.
UNFINISHED = ("SKIPPED", "UNAVAILABLE", "ERROR", "APP_LEFT", "APP_UNKNOWN")


def _attempted(organization_id: UUID, account_id: UUID) -> None:
    """Guarda el intento en el scope de la cuenta; si falla, solo se registra su tipo."""
    ctx = TenantContext(organization_id, "celery")
    try:
        with tenant_scope(ctx):
            accounts.note_attempt(ctx, channel_account_id=account_id)
    except Exception as error:  # noqa: BLE001 — la pasada sigue con las demás
        logger.error("channel.healthcheck_attempt_failed", error=type(error).__name__)


@platform_task(name="conversations.reseal_credentials")
def reseal_credentials(max_orgs: int = 50, batch_size: int = 100) -> dict[str, int]:
    """Vuelve a cifrar con la clave vigente los tokens de las cuentas de canal que quedaron con
    otra (F7-02b, ADR-022 §5). Devuelve la clave vigente en este proceso y cuántos volvió a
    cifrar, cuántos no pudo abrir y cuántos dejó para otra pasada."""
    return credentials.reseal(max_orgs=max_orgs, batch_size=batch_size)


@platform_task(name="conversations.process_webhook_ingress", ignore_result=True)
def process_webhook_ingress(batch_size: int = 50) -> dict[str, int]:
    """Enruta los ítems recibidos de los webhooks de Meta (F7-03b): reclama lotes, resuelve la
    cuenta y los cierra. Sin tenant al empezar: el de cada ítem sale de la cuenta registrada."""
    return ingress.process(batch_size, history=False)


@platform_task(name="conversations.process_history_ingress", ignore_result=True)
def process_history_ingress(rounds: int = 1) -> dict[str, int]:
    """F7-13j2: los trozos del historial, de uno en uno y en otra cola (la lenta, de un proceso),
    sin ocupar la del entrante en vivo; cada pasada dura `history.BUDGET` más un hilo."""
    return ingress.process(1, rounds, history=True)


@platform_task(name="conversations.purge_webhook_ingress", ignore_result=True)
def purge_webhook_ingress(days: int = 90, batch_size: int = 1000) -> int:
    """Borra los ítems de los webhooks de más de `days` días: el tope, no el plazo normal."""
    return ingress.purge(days, batch_size)


@platform_task(name="conversations.purge_media", ignore_result=True)
def purge_media() -> dict[str, int]:
    """MEDIA-10: los medios vencidos (`retention.purge`); con `MEDIA_PURGE_MODE=off`, nada."""
    return retention.purge()


@platform_task(name="conversations.meta_alerts", ignore_result=True)
def meta_alerts() -> list[str]:
    """F7-11a: métricas y alertas de la ingesta de Meta por ventana (`ingest_alerts.sweep`)."""
    return ingest_alerts.sweep()


@platform_task(name="conversations.token_expiry", ignore_result=True)
def token_expiry(backfill: bool = False) -> dict[str, int]:
    """F7b-12: los avisos de caducidad de los tokens de página (`expiry.sweep`)."""
    return expiry.sweep(backfill=backfill)
