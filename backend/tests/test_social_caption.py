"""MEDIA-07b: el pie de un adjunto a Instagram o Messenger sale como un segundo mensaje, y solo
después de que Meta acepte el adjunto (ADR-054 §4, C6). Retenido (`held_for_id`), ni el reclamo ni
el barredor lo despachan y la base no lo deja pasar a `SENDING`. Graph API falsa de la página y
PostgreSQL real con `crm_app`; los plazos se mueven en la base, nunca con el reloj."""

import threading
from types import SimpleNamespace
from typing import Any
from uuid import uuid4, uuid5

import psycopg
import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection
from django.db.models import Q
from django.test import Client

from apps.conversations import commands, delivery, meta_page, tasks
from apps.conversations.channels import SendResult
from apps.conversations.commands import ClientMessageConflict
from apps.conversations.models import ChannelAccount, Message
from core.tenancy.scope import tenant_scope
from tests.conftest import migrator_conninfo
from tests.meta_sim import social
from tests.meta_sim.page_graph import FakePageGraph
from tests.test_antivirus import clamd
from tests.test_conversation_commands import run
from tests.test_conversations_api import BASE
from tests.test_conversations_dispatch import backdate, queue_in_b, state
from tests.test_media_upload_api import form, reads, upload
from tests.test_memberships import ctx
from tests.test_outbound_media import blobs, deliver, prepare, queue, window
from tests.test_pipelines_tables import as_migrator
from tests.test_self_context import real_stack
from tests.test_social_outbound import graph, talk
from tests.test_social_reply_limits import agent
from tests.test_whatsapp_outbound import redis, world, writer

__all__ = ["agent", "blobs", "clamd", "graph", "reads", "real_stack", "redis", "world", "writer"]
pytestmark = pytest.mark.usefixtures("tenant_db", "clamd", "blobs")
SOCIAL = ("INSTAGRAM", "MESSENGER")
SAID = "Te paso la cotización 🐶"


@pytest.fixture(autouse=True)
def media_on(settings: Any) -> None:
    settings.META_MEDIA_SEND_ENABLED = True  # C6: apagado por omisión


def pair(world: SimpleNamespace, platform: str = "INSTAGRAM") -> tuple[Message, Message]:
    """Un adjunto con pie: el adjunto y su pie retenido."""
    attached, created = queue(world, talk(world, platform), caption=SAID)
    assert created
    return attached, held(world, attached)


def held(world: SimpleNamespace, attached: Message) -> Message:
    with tenant_scope(ctx(world.a)):
        found = uuid5(commands.CAPTION_NS, str(attached.client_message_id))
        made: Message = Message.objects.get(client_message_id=found)
        return made


def queued_events(migrator: Any, message: Message) -> int:
    sql = "SELECT count(*) FROM outbox_events WHERE event_type = %s AND aggregate_id = %s"
    return int(migrator.execute(sql, ["message.queued", message.pk]).fetchone()[0])


def texts(graph: FakePageGraph) -> list[str]:
    return [s["message"]["text"] for s in graph.sent if "text" in s["message"]]


def echo(world: SimpleNamespace, message: Message, n: int = 1) -> None:
    """El eco de Meta del envío `n`, con la ficha del mensaje (Instagram: sin `app_id`)."""
    token = state(world, message).echo_token
    event = social.echo(social.INSTAGRAM, "", mid=f"m_SIMOUT{n:06d}", app_id=None, metadata=token)
    with tenant_scope(ctx(world.a)) as tenant:
        account = ChannelAccount.objects.get(pk=message.channel_account_id)
        assert delivery.social(tenant, account, event) is None


def sweep(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []
    monkeypatch.setattr(
        tasks.dispatch_message, "apply_async", lambda kwargs, **_: sent.append(kwargs["message_id"])
    )
    tasks.sweep_queued()
    return sent


@pytest.mark.parametrize("platform", SOCIAL)
def test_the_caption_waits_for_the_attachment_and_goes_out_after_it_once(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any, platform: str
) -> None:
    attached, caption = pair(world, platform)
    assert (attached.body, attached.message_type, caption.body) == ("Imagen", "IMAGE", SAID)
    assert caption.held_for_id == attached.pk and caption.not_before is not None
    assert (queued_events(migrator, attached), queued_events(migrator, caption)) == (1, 0)
    assert deliver(world, caption).delivery_status == "QUEUED" and graph.calls == []  # retenido
    assert deliver(world, attached).delivery_status == "SENT"
    released = state(world, caption)
    assert (released.held_for_id, released.not_before, released.delivery_status) == (
        None, None, "QUEUED",
    )  # fmt: skip
    assert queued_events(migrator, caption) == 1
    assert deliver(world, caption).delivery_status == "SENT"
    assert deliver(world, caption).delivery_status == deliver(world, attached).delivery_status
    first, second = graph.sent  # cada uno una vez
    assert "attachment" in first["message"] and second["message"]["text"] == SAID
    assert first["message"]["metadata"] != second["message"]["metadata"]  # cada uno, su burbuja


@pytest.mark.parametrize(
    ("outcome", "reason", "detail"),
    [("unreachable", "RECIPIENT_UNREACHABLE", "551"), ("token", "TOKEN_INVALID", "190"),
     ("window", "WINDOW_CLOSED", None), ("off", "ADAPTER_REJECTED", None)],
)  # fmt: skip
def test_an_attachment_that_fails_fails_its_caption_with_its_reason_and_no_meta_number(
    world: SimpleNamespace, graph: FakePageGraph, settings: Any, outcome: str, reason: str,
    detail: str | None,
) -> None:  # fmt: skip
    attached, caption = pair(world)
    if outcome == "window":
        window(world, SimpleNamespace(pk=attached.conversation_id), 200)
    elif outcome == "off":
        settings.META_MEDIA_SEND_ENABLED = False  # C6: apagado después de encolar
    else:
        graph.then("ok", outcome)  # la subida sale; Meta rechaza el envío
    saved = deliver(world, attached)
    assert (saved.delivery_status, saved.provider_error_code) == ("FAILED", reason)
    assert saved.provider_error_detail == detail
    closed = state(world, caption)
    assert (closed.delivery_status, closed.provider_error_code) == ("FAILED", reason)
    assert closed.provider_error_detail is None and texts(graph) == []
    assert deliver(world, caption).delivery_status == "FAILED" and texts(graph) == []


def test_an_upload_that_is_retried_keeps_the_caption_held_until_the_attachment_goes(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any
) -> None:
    attached, caption = pair(world)
    graph.then("server")
    with pytest.raises(RuntimeError, match="retry"):
        deliver(world, attached)
    assert state(world, caption).held_for_id == attached.pk
    migrator.execute("UPDATE messages SET not_before = NULL WHERE id = %s", [attached.pk])
    assert deliver(world, attached).delivery_status == "SENT"
    assert deliver(world, caption).delivery_status == "SENT" and texts(graph) == [SAID]


@pytest.mark.parametrize("outcome", ["timeout_after", "cut_after", "no_mid"])
def test_an_ambiguous_attachment_never_releases_its_caption_until_it_gives_up(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any, monkeypatch: pytest.MonkeyPatch,
    settings: Any, outcome: str,
) -> None:  # fmt: skip
    """Ambiguo o caído tras el POST: ni el plazo, ni su eco, ni un «aceptado» antes del eco lo
    liberan (el «aceptado» que llega después del eco sí: abajo)."""
    attached, caption = pair(world)
    graph.then("ok", outcome)
    assert deliver(world, attached).delivery_status == "SENDING"  # Meta pudo recibirlo
    assert deliver(world, caption).delivery_status == "QUEUED"
    migrator.execute("UPDATE messages SET sending_at = now() - interval '1 hour' WHERE id = %s",
                     [attached.pk])  # fmt: skip
    assert tasks.sweep_sending() == 1
    assert state(world, attached).provider_error_code == "PROVIDER_UNKNOWN"
    late = SendResult(True, external_id="m_SIMOUT000001")
    with tenant_scope(ctx(world.a)) as tenant:  # la respuesta del adaptador, tras el plazo
        assert commands.settle_outbound(tenant, message_id=attached.pk, result=late) is None
    echo(world, attached)
    assert state(world, attached).delivery_status == "SENT"  # lo reconcilió el eco
    backdate(migrator, caption, settings.INBOX_SWEEP_AFTER_MINUTES + 1)
    migrator.execute("UPDATE messages SET not_before = now() WHERE id = %s", [caption.pk])
    assert str(caption.pk) not in sweep(monkeypatch)  # pasada su espera: sigue retenido
    assert deliver(world, caption).delivery_status == "QUEUED"
    backdate(migrator, caption, settings.INBOX_GIVE_UP_AFTER_MINUTES + 1)
    sweep(monkeypatch)
    closed = state(world, caption)
    assert (closed.delivery_status, closed.provider_error_code) == ("FAILED", "RETRIES_EXHAUSTED")
    assert texts(graph) == [] and queued_events(migrator, caption) == 0


def test_a_late_acceptance_after_the_echo_reconciled_the_deadline_releases_the_caption_once(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any
) -> None:
    """El plazo lo cierra `PROVIDER_UNKNOWN`, el eco prueba que Meta lo recibió (`SENT`) y llega
    el «aceptado» tardío del adaptador: se libera, una vez. Sin eco, nunca (arriba)."""
    attached, caption = pair(world)
    graph.then("ok", "timeout_after")
    assert deliver(world, attached).delivery_status == "SENDING"
    migrator.execute("UPDATE messages SET sending_at = now() - interval '1 hour' WHERE id = %s",
                     [attached.pk])  # fmt: skip
    assert tasks.sweep_sending() == 1
    echo(world, attached)
    assert state(world, attached).delivery_status == "SENT"  # lo reconcilió el eco
    assert state(world, caption).held_for_id == attached.pk  # el eco solo no libera
    late = SendResult(True, external_id="m_SIMOUT000001")
    for _ in range(2):  # el «aceptado» tardío, y otra vez: una sola liberación
        with tenant_scope(ctx(world.a)) as tenant:
            assert commands.settle_outbound(tenant, message_id=attached.pk, result=late) is None
    assert state(world, caption).held_for_id is None and queued_events(migrator, caption) == 1
    assert deliver(world, caption).delivery_status == "SENT" and texts(graph) == [SAID]


def test_an_echo_before_the_adapter_answer_releases_the_caption_exactly_once(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any
) -> None:
    attached, caption = pair(world)

    class EchoFirst(meta_page.PageAdapter):
        def send(self, claim: Any) -> SendResult:
            result = super().send(claim)
            echo(world, attached)  # el webhook se confirma antes que la respuesta
            assert state(world, attached).delivery_status == "SENT"
            return result

    tasks.deliver(SimpleNamespace(request=SimpleNamespace(retries=0)), world.a, attached.pk,
                  resolve=lambda _: EchoFirst())  # fmt: skip
    assert state(world, caption).held_for_id is None and queued_events(migrator, caption) == 1
    with tenant_scope(ctx(world.a)) as tenant:  # otra respuesta igual: nada más
        ok = SendResult(True, external_id="m_SIMOUT000001")
        assert commands.settle_outbound(tenant, message_id=attached.pk, result=ok) is None
    assert queued_events(migrator, caption) == 1
    assert deliver(world, caption).delivery_status == "SENT" and texts(graph) == [SAID]


def test_two_settles_at_once_release_the_caption_once(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any
) -> None:
    attached, caption = pair(world)
    with tenant_scope(ctx(world.a)) as tenant:
        assert commands.claim_outbound(tenant, message_id=attached.pk) is not None
    start, errors = threading.Barrier(2), list[BaseException]()

    def go() -> None:
        try:
            start.wait(timeout=10)
            with tenant_scope(ctx(world.a)) as tenant:
                ok = SendResult(True, external_id="m_SIMOUT000009")
                commands.settle_outbound(tenant, message_id=attached.pk, result=ok)
        except BaseException as error:  # noqa: BLE001 — se comprueba abajo
            errors.append(error)
        finally:
            connection.close()

    both = [threading.Thread(target=go) for _ in range(2)]
    for thread in both:
        thread.start()
    for thread in both:
        thread.join(timeout=20)
    assert errors == [] and state(world, attached).delivery_status == "SENT"
    assert state(world, caption).held_for_id is None and queued_events(migrator, caption) == 1


def test_a_caption_the_sweeper_already_failed_is_never_released_by_a_late_acceptance(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any, monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:  # fmt: skip
    attached, caption = pair(world)
    with tenant_scope(ctx(world.a)) as tenant:
        assert commands.claim_outbound(tenant, message_id=attached.pk) is not None
    backdate(migrator, caption, settings.INBOX_GIVE_UP_AFTER_MINUTES + 1)
    sweep(monkeypatch)  # el plazo cierra el pie mientras el adjunto sigue en vuelo
    with tenant_scope(ctx(world.a)) as tenant:
        ok = SendResult(True, external_id="m_SIMOUT000001")
        assert commands.settle_outbound(tenant, message_id=attached.pk, result=ok) is not None
    closed = state(world, caption)
    assert (closed.delivery_status, closed.held_for_id) == ("FAILED", attached.pk)
    assert queued_events(migrator, caption) == 0


def test_a_held_caption_is_never_claimed_or_swept_even_past_its_wait(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any, monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:  # fmt: skip
    """Como si el plazo del barredor hubiera crecido: la retención no depende de `not_before`."""
    attached, caption = pair(world)
    plain, _ = run(world, commands.record_outbound, conversation_id=attached.conversation_id,
                   client_message_id=uuid4(), body="Hola", purpose="CUSTOMER_REPLY")  # fmt: skip
    for message in (attached, caption, plain):
        backdate(migrator, message, settings.INBOX_SWEEP_AFTER_MINUTES + 1)
    migrator.execute("UPDATE messages SET not_before = now() WHERE id = %s", [caption.pk])
    assert sorted(sweep(monkeypatch)) == sorted([str(attached.pk), str(plain.pk)])
    with tenant_scope(ctx(world.a)) as tenant:
        assert commands.claim_outbound(tenant, message_id=caption.pk) is None
    kept = state(world, caption)
    assert (kept.delivery_status, kept.held_for_id) == ("QUEUED", attached.pk)
    assert graph.calls == []


def test_the_previous_image_never_sends_a_held_caption_and_still_sends_the_rest(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any, monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:  # fmt: skip
    """ADR-033 §7: el reclamo y el barredor de `main` (sin el filtro `UNHELD`) sobre el esquema
    nuevo. Con su espera, el barredor no lo toca; pasada, el reclamo choca con `messages_held_ck`:
    nada sale, el pie sigue retenido y los demás mensajes del lote salen."""
    attached, caption = pair(world)
    plain, _ = run(world, commands.record_outbound, conversation_id=attached.conversation_id,
                   client_message_id=uuid4(), body="Hola", purpose="CUSTOMER_REPLY")  # fmt: skip
    monkeypatch.setattr(commands, "UNHELD", Q(), raising=False)
    for message in (caption, plain):
        backdate(migrator, message, settings.INBOX_SWEEP_AFTER_MINUTES + 1)
    assert sweep(monkeypatch) == [str(plain.pk)]  # `not_before`: el pie aún espera
    migrator.execute("UPDATE messages SET not_before = NULL")
    assert sorted(sweep(monkeypatch)) == sorted([str(caption.pk), str(plain.pk)])
    migrator.execute("UPDATE messages SET not_before = NULL")
    with pytest.raises(DatabaseError) as caught:
        tasks.deliver(SimpleNamespace(request=SimpleNamespace(retries=0)), world.a, caption.pk)
    assert caught.value.__cause__.diag.constraint_name == "messages_held_ck"  # type: ignore[union-attr]
    kept = state(world, caption)
    assert (kept.delivery_status, kept.held_for_id, kept.echo_token) == (
        "QUEUED",
        attached.pk,
        None,
    )
    assert deliver(world, plain).delivery_status == "SENT" and texts(graph) == ["Hola"]


def test_the_database_keeps_a_held_caption_in_the_queue_and_in_its_organization(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any
) -> None:
    attached, caption = pair(world)
    theirs = queue_in_b(world).pk
    for sql, args, rule in (
        ("UPDATE messages SET delivery_status = 'SENDING' WHERE id = %s", [caption.pk],
         "messages_held_ck"),
        ("UPDATE messages SET held_for_id = id WHERE id = %s", [caption.pk], "messages_held_ck"),
        ("UPDATE messages SET held_for_id = %s WHERE id = %s", [theirs, caption.pk],
         "messages_held_for_fk"),
        ("UPDATE messages SET held_for_id = %s WHERE id = %s", [caption.pk, attached.pk],
         "messages_held_ck"),  # un adjunto nunca espera
    ):  # fmt: skip
        with pytest.raises(DatabaseError) as caught:
            with tenant_scope(ctx(world.a)), connection.cursor() as cursor:
                cursor.execute(sql, args)
        assert caught.value.__cause__.diag.constraint_name == rule  # type: ignore[union-attr]
    with tenant_scope(ctx(world.b)) as tenant:  # otra organización: no existe
        ok = SendResult(True, external_id="m_SIMOUT000001")
        assert commands.settle_outbound(tenant, message_id=attached.pk, result=ok) is None
        assert not Message.objects.filter(held_for_id__isnull=False).exists()
    assert state(world, caption).held_for_id == attached.pk


def test_a_claim_that_fails_the_attachment_never_waits_for_the_lock_of_its_caption(
    world: SimpleNamespace, graph: FakePageGraph
) -> None:
    """El reclamo ya tiene la conversación: si esperara al pie (que el barredor bloquea antes que
    la conversación), sería un abrazo mortal. Lo salta; el barredor lo cierra."""
    attached, caption = pair(world)
    window(world, SimpleNamespace(pk=attached.conversation_id), 200)
    done = threading.Event()

    def go() -> None:
        try:
            deliver(world, attached)
            done.set()
        finally:
            connection.close()

    with psycopg.connect(migrator_conninfo()) as sweeper:  # el barredor, con el pie bloqueado
        sweeper.execute("SELECT 1 FROM messages WHERE id = %s FOR NO KEY UPDATE", [caption.pk])
        thread = threading.Thread(target=go)
        thread.start()
        finished = done.wait(timeout=15)
        sweeper.rollback()
    thread.join(timeout=15)
    assert finished and state(world, attached).provider_error_code == "WINDOW_CLOSED"
    assert state(world, caption).delivery_status == "QUEUED"  # lo cierra quien lo tenía


def test_a_replay_is_the_same_two_messages_and_another_caption_is_a_conflict(
    world: SimpleNamespace, agent: Client, migrator: Any
) -> None:
    convo, key = talk(world, "MESSENGER").pk, str(uuid4())
    first = upload(agent, convo, form(caption=SAID, client_message_id=key))
    assert (first.status_code, first.json()["body"]) == (202, "Imagen")
    again = upload(agent, convo, form(caption=SAID, client_message_id=key))
    assert (again.status_code, again.json()["id"]) == (200, first.json()["id"])
    for other in (form(client_message_id=key), form(caption="Otro", client_message_id=key)):
        refused = upload(agent, convo, other)
        assert (refused.status_code, refused.json()["code"]) == (409, "CLIENT_MESSAGE_ID_TAKEN")
    assert migrator.execute("SELECT count(*) FROM messages").fetchone() == (2,)
    channel = agent.get(f"{BASE}{convo}/").json()["channel"]
    assert (channel["accepts_media"], channel["accepts_caption"]) == (True, True)


def test_the_command_refuses_a_replay_with_another_caption_or_a_taken_caption_id(
    world: SimpleNamespace, migrator: Any
) -> None:
    convo, made, key = talk(world, "INSTAGRAM"), prepare(world), uuid4()
    queue(world, convo, media=made, caption=SAID, client_message_id=key)
    for caption in ("Otro", None):
        with pytest.raises(ClientMessageConflict):
            queue(world, convo, media=made, caption=caption, client_message_id=key)
    taken = uuid4()
    planted = uuid5(commands.CAPTION_NS, str(taken))
    run(world, commands.record_outbound, conversation_id=convo.pk, body=SAID,
        client_message_id=planted, purpose="CUSTOMER_REPLY")  # fmt: skip
    with pytest.raises(ClientMessageConflict):  # su id ya es de otro texto: nada se crea
        queue(world, convo, media=prepare(world), caption=SAID, client_message_id=taken)
    assert migrator.execute("SELECT count(*) FROM messages").fetchone() == (3,)


VALID = "SELECT count(*) FROM pg_constraint WHERE conname LIKE 'messages_held%%' AND convalidated"


def test_the_migration_goes_back_only_without_a_held_caption_and_forward_again(
    world: SimpleNamespace, migrator: Any
) -> None:
    attached, caption = pair(world)
    with as_migrator(), pytest.raises(RuntimeError, match="retenidos"):  # saldría sin su adjunto
        call_command("migrate", "conversations", "0105", verbosity=0)
    migrator.execute("DELETE FROM messages WHERE id = ANY(%s)", [[caption.pk, attached.pk]])
    with as_migrator():
        call_command("migrate", "conversations", "0105", verbosity=0)
        call_command("migrate", "conversations", verbosity=0)
    assert migrator.execute(VALID).fetchone() == (2,)
