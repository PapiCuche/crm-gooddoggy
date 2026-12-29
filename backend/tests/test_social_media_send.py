"""MEDIA-07: imagen y PDF a Instagram y Messenger por la Attachment Upload API (ADR-054 §4) contra
la Graph API falsa de la página (`tests/meta_sim/page_graph.py`): la subida con el token solo a la
Graph API, el envío solo con su `attachment_id` (nunca una URL), la tabla de tipos y topes del canal
(`limits.media_caps`), el `sha256` y el antivirus antes de enviar, la subida que se repite sin
llegar al cliente, el envío ambiguo que no se reenvía, sin pie de foto (400) y el tenant.
PostgreSQL real con `crm_app`; el antivirus, el falso de `test_antivirus`."""

import dataclasses
import json
import logging
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from django.test import Client
from django.test.client import encode_multipart

from apps.conversations import (
    channels,
    commands,
    delivery,
    limits,
    meta_page,
    outbound_media,
    whatsapp,
)
from apps.conversations.commands import CaptionNotSupported, MediaNotSupported
from apps.conversations.models import ChannelAccount, Message
from apps.files.models import File
from core import http
from core.storage.memory import InMemoryStorage
from core.tenancy.scope import tenant_scope
from tests.logs import log_text
from tests.meta_sim import GRAPH_VERSION, social
from tests.meta_sim.page_graph import FakePageGraph
from tests.meta_sim.social import IGSID, PAGE_ID, PSID
from tests.test_antivirus import FakeClamd, clamd
from tests.test_conversations_api import BASE
from tests.test_conversations_dispatch import state
from tests.test_media_upload_api import B, form, named, reads, upload
from tests.test_memberships import ctx
from tests.test_outbound_media import JPEG, PDF, blobs, deliver, prepare, queue
from tests.test_self_context import NOT_FOUND, real_stack, reply, signed
from tests.test_social_outbound import graph, talk
from tests.test_social_reply_limits import agent, nothing_written
from tests.test_whatsapp_outbound import redis, world, writer

__all__ = ["agent", "blobs", "clamd", "graph", "reads", "real_stack", "redis", "world", "writer"]
pytestmark = pytest.mark.usefixtures("tenant_db", "clamd", "blobs")
SOCIAL = ("INSTAGRAM", "MESSENGER")
KINDS = [(JPEG, "image", "image/jpeg"), (PDF, "file", "application/pdf")]
DUMPS = (
    "SELECT * FROM messages", "SELECT * FROM audit_logs", "SELECT * FROM outbox_events",
    "SELECT * FROM files",
)  # fmt: skip
PNG_AS_PDF = b"\x89PNG\r\n\x1a\n" + b"p" * 40


@pytest.fixture(autouse=True)
def media_on(settings: Any) -> None:
    """C6: el envío de medios a Instagram y Messenger, encendido para estas pruebas."""
    settings.META_MEDIA_SEND_ENABLED = True


@pytest.mark.parametrize("value", [False, None, "true", 1, "1"])  # solo `True` cuenta
@pytest.mark.parametrize("platform", SOCIAL)
def test_with_the_switch_off_no_social_channel_takes_media_and_whatsapp_is_unchanged(
    world: SimpleNamespace, agent: Client, graph: FakePageGraph, migrator: Any,
    reads: list[int], blobs: InMemoryStorage, settings: Any, platform: str, value: Any,
) -> None:  # fmt: skip
    convo = talk(world, platform)
    queued, _ = queue(world, convo)  # encolado con el envío encendido
    settings.META_MEDIA_SEND_ENABLED = value
    assert limits.media_caps(platform) == {} and not limits.takes_media(platform)
    assert limits.media_caps("WHATSAPP") == limits.media_caps("SANDBOX") == outbound_media.CAPS
    saved = deliver(world, queued)  # el adaptador tampoco lo envía
    assert (saved.delivery_status, saved.provider_error_code) == ("FAILED", "ADAPTER_REJECTED")
    assert graph.calls == []
    with pytest.raises(MediaNotSupported):
        queue(world, convo, media=prepare(world))
    blobs.objects.clear()
    reads.clear()
    refused = upload(agent, convo.pk)
    assert (refused.status_code, refused.json()["code"]) == (409, "MEDIA_NOT_SUPPORTED_BY_CHANNEL")
    assert reads == [] and blobs.objects == {}  # antes de leer el cuerpo
    channel = agent.get(f"{BASE}{convo.pk}/").json()["channel"]
    assert channel["accepts_media"] is False  # el compositor no muestra el clip
    assert migrator.execute("SELECT count(*) FROM messages").fetchone() == (1,)


@pytest.mark.parametrize(("status", "raw"), [(413, b"<html>Too large</html>"), (400, b"{}"),
                                             (403, b'{"error": {"code": "x"}}')])  # fmt: skip
def test_an_upload_4xx_without_a_readable_code_fails_with_its_http_status(
    world: SimpleNamespace, graph: FakePageGraph, monkeypatch: pytest.MonkeyPatch,
    status: int, raw: bytes,
) -> None:  # fmt: skip
    message, _ = queue(world, talk(world, "MESSENGER"))
    real = graph.handle

    def proxy(method: str, target: str, *args: Any) -> Any:
        if target.endswith("/message_attachments"):  # un proxy delante, sin el JSON de Meta
            return status, {"Content-Type": "text/html"}, raw
        return real(method, target, *args)

    monkeypatch.setattr(graph, "handle", proxy)
    saved = deliver(world, message)  # definitivo: nunca un reintento
    assert (saved.delivery_status, saved.provider_error_code) == ("FAILED", "PROVIDER_REJECTED")
    assert saved.provider_error_detail == str(status) and graph.sent == []


def test_an_upload_429_without_a_code_is_retried(
    world: SimpleNamespace, graph: FakePageGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    message, _ = queue(world, talk(world, "INSTAGRAM"))
    monkeypatch.setattr(graph, "handle", lambda *args: (429, {}, b"Too Many Requests"))
    with pytest.raises(RuntimeError, match="retry"):
        deliver(world, message)
    assert state(world, message).delivery_status == "QUEUED"


@pytest.mark.parametrize("platform", SOCIAL)
@pytest.mark.parametrize(("data", "kind", "mime"), KINDS)
def test_an_image_or_a_pdf_is_uploaded_and_sent_only_by_its_attachment_id(
    world: SimpleNamespace, graph: FakePageGraph, platform: str, data: bytes, kind: str, mime: str
) -> None:
    message, _ = queue(world, talk(world, platform), data, name="Cotización.pdf")
    saved = deliver(world, message)
    assert (saved.delivery_status, saved.external_message_id) == ("SENT", "m_SIMOUT000001")
    upload_call, send_call = graph.calls
    assert upload_call["path"] == f"/{GRAPH_VERSION}/{PAGE_ID}/message_attachments"  # la página
    assert send_call["path"] == f"/{GRAPH_VERSION}/{PAGE_ID}/messages"
    (made,) = graph.uploads
    assert (made["type"], made["mime"], made["data"]) == (kind, mime, data)
    assert made["platform"] == ("instagram" if platform == "INSTAGRAM" else None)  # [M8]
    (sent,) = graph.sent
    assert sent["recipient"] == {"id": IGSID if platform == "INSTAGRAM" else PSID}
    assert sent["message"] == {
        "attachment": {"type": kind, "payload": {"attachment_id": made["attachment_id"]}},
        "metadata": saved.echo_token,
    }  # sin texto, sin pie y sin `url`
    assert "url" not in json.dumps(sent)


def test_the_attachment_id_and_meta_text_are_never_stored_audited_or_logged(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    convo = talk(world, "INSTAGRAM")
    sent, _ = queue(world, convo)
    refused, _ = queue(world, convo, PDF)
    assert deliver(world, sent).delivery_status == "SENT"
    graph.then("ok", "unreachable")  # la subida sale bien; Meta rechaza el envío con su texto
    saved = deliver(world, refused)
    assert (saved.provider_error_code, saved.provider_error_detail) == (
        "RECIPIENT_UNREACHABLE",
        "551",
    )
    ids = [u["attachment_id"] for u in graph.uploads]
    stored = " ".join(str(migrator.execute(sql).fetchall()) for sql in DUMPS)
    for secret in (*ids, "isn't receiving", "SIMTRACE", "message_attachments"):
        assert secret not in stored and secret not in log_text(caplog)


@pytest.mark.parametrize("outcome", ["server", "cut", "timeout", "rate_limit", "cut_after"])
def test_an_upload_that_fails_is_retried_with_a_new_upload_and_one_send(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any, outcome: str
) -> None:
    message, _ = queue(world, talk(world, "MESSENGER"))
    graph.then(outcome)
    with pytest.raises(RuntimeError, match="retry"):  # nada llegó al cliente: se repite
        deliver(world, message)
    assert state(world, message).delivery_status == "QUEUED" and graph.sent == []
    migrator.execute("UPDATE messages SET not_before = NULL")  # pasada su espera
    assert deliver(world, message).delivery_status == "SENT"
    assert len(graph.sent) == 1 and graph.sent[0]["message"]["attachment"]["payload"] == {
        "attachment_id": graph.uploads[-1]["attachment_id"]
    }  # el id de la subida nueva


@pytest.mark.parametrize(
    ("outcome", "reason", "detail"),
    [("invalid", "PROVIDER_REJECTED", "100"), ("token", "TOKEN_INVALID", "190"),
     ("permission_10", "PROVIDER_REJECTED", "10")],
)  # fmt: skip
def test_an_upload_that_meta_refuses_fails_with_its_number_and_sends_nothing(
    world: SimpleNamespace, graph: FakePageGraph, outcome: str, reason: str, detail: str
) -> None:
    message, _ = queue(world, talk(world, "INSTAGRAM"))
    graph.then(outcome)
    saved = deliver(world, message)  # un 4xx de Meta: definitivo, nunca un reintento
    assert (saved.delivery_status, saved.provider_error_code) == ("FAILED", reason)
    assert saved.provider_error_detail == detail and graph.sent == []


@pytest.mark.parametrize("outcome", ["timeout", "timeout_after", "cut_after", "server", "no_mid"])
def test_a_send_that_may_have_gone_after_the_upload_is_never_resent(
    world: SimpleNamespace, graph: FakePageGraph, outcome: str
) -> None:
    message, _ = queue(world, talk(world, "INSTAGRAM"))
    graph.then("ok", outcome)  # la subida sale bien; del envío no se sabe
    assert deliver(world, message).delivery_status == "SENDING"
    assert deliver(world, message).delivery_status == "SENDING"  # otro intento: nada
    assert len(graph.uploads) == 1 and len(graph.sent) == (
        0 if outcome in ("timeout", "server") else 1
    )


def test_the_bubble_follows_the_real_delivery_state(
    world: SimpleNamespace, graph: FakePageGraph
) -> None:
    convo = talk(world, "INSTAGRAM")
    saved = deliver(world, queue(world, convo)[0])
    assert saved.delivery_status == "SENT" and saved.read_at is None  # el resultado del adaptador
    with tenant_scope(ctx(world.a)) as tenant:
        account = ChannelAccount.objects.get(pk=convo.channel_account_id)
        read = social.read(social.INSTAGRAM, mid=saved.external_message_id or "")
        assert delivery.social(tenant, account, read) is None
    assert state(world, saved).delivery_status == "READ"


def test_an_upload_reply_without_a_numeric_id_is_retried_and_nothing_is_sent(
    world: SimpleNamespace, graph: FakePageGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    message, _ = queue(world, talk(world, "MESSENGER"))
    real = graph.handle

    def odd(method: str, target: str, *args: Any) -> Any:
        status, headers, raw = real(method, target, *args)
        return (status, headers, b'{"attachment_id": "../1234567"}') if target.endswith(
            "/message_attachments"
        ) else (status, headers, raw)  # fmt: skip

    monkeypatch.setattr(graph, "handle", odd)
    with pytest.raises(RuntimeError, match="retry"):
        deliver(world, message)
    assert graph.sent == []


def test_a_changed_blob_or_one_over_the_channel_cap_or_a_caption_sends_nothing(
    world: SimpleNamespace, graph: FakePageGraph, blobs: InMemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    convo = talk(world, "INSTAGRAM")
    (changed, _), (big, _), (captioned, _) = (queue(world, convo) for _ in range(3))
    with tenant_scope(ctx(world.a)):
        keys = {f.pk: f.storage_key for f in File.objects.all()}
    data, info = blobs.objects[keys[changed.file_id]]
    blobs.objects[keys[changed.file_id]] = (data + b"!", info)  # otro contenido, otro `sha256`
    assert deliver(world, changed).provider_error_code == "ADAPTER_REJECTED"
    kept = limits.MEDIA_CAPS["INSTAGRAM"]
    monkeypatch.setitem(limits.MEDIA_CAPS, "INSTAGRAM", {"IMAGE": len(JPEG) - 1, "DOCUMENT": 1})
    assert deliver(world, big).provider_error_code == "ADAPTER_REJECTED"  # el tope del canal
    monkeypatch.setitem(limits.MEDIA_CAPS, "INSTAGRAM", kept)
    with tenant_scope(ctx(world.a)) as tenant:
        claim = commands.claim_outbound(tenant, message_id=captioned.pk)
    assert claim is not None
    sent = meta_page.PageAdapter().send(dataclasses.replace(claim, body="Mira"))
    assert sent.reason == "ADAPTER_REJECTED"  # un pie nunca se pierde en silencio
    assert graph.calls == []


@pytest.mark.parametrize("scan", ["PENDING", "INFECTED", "ERROR"])
def test_only_a_clean_file_is_claimed_for_instagram_or_messenger(
    world: SimpleNamespace, graph: FakePageGraph, migrator: Any, scan: str
) -> None:
    message, _ = queue(world, talk(world, "MESSENGER"))
    migrator.execute("UPDATE files SET scan_status = %s", [scan])
    saved = deliver(world, message)
    assert (saved.delivery_status, saved.provider_error_code) == ("FAILED", "MEDIA_NOT_SCANNED")
    assert graph.calls == []


def test_a_page_id_that_is_not_a_meta_id_never_builds_a_url(graph: FakePageGraph) -> None:
    media = channels.Media("IMAGE", "k", "image/jpeg", "0" * 64, "imagen.jpg")
    claim = channels.Claim(
        uuid4(), uuid4(), "MESSENGER", f"{PAGE_ID}/../x", PSID, "Imagen",
        credential=object(), media=media,  # type: ignore[arg-type]
    )  # fmt: skip
    with pytest.raises(ValueError, match="identificador"):
        meta_page.PageAdapter().send(claim)
    assert graph.calls == []


def test_the_upload_runs_under_its_deadline_and_the_send_does_not(
    world: SimpleNamespace, graph: FakePageGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, real = [], http.request

    def watched(method: str, url: str, **kwargs: Any) -> Any:
        dog = http._watchdog.get()
        seen.append((url.rsplit("/", 1)[1], dog and dog._timer.interval))
        return real(method, url, **kwargs)

    monkeypatch.setattr(http, "request", watched)
    assert deliver(world, queue(world, talk(world, "INSTAGRAM"))[0]).delivery_status == "SENT"
    assert seen == [("message_attachments", whatsapp.UPLOAD_SECONDS), ("messages", None)]


def test_each_type_takes_the_smaller_of_the_channel_cap_and_the_common_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    common = outbound_media.CAPS
    assert limits.media_caps("INSTAGRAM") == limits.media_caps("MESSENGER") == common
    assert limits.media_caps("WHATSAPP") == limits.media_caps("SANDBOX") == common
    monkeypatch.setitem(limits.MEDIA_CAPS, "INSTAGRAM", {"IMAGE": 1000})  # solo imagen, menor
    assert limits.media_caps("INSTAGRAM") == {"IMAGE": 1000}
    assert limits.takes_caption("WHATSAPP") and not limits.takes_caption("INSTAGRAM")


@pytest.mark.parametrize("platform", SOCIAL)
def test_a_caption_to_instagram_or_messenger_is_refused_before_anything_is_written(
    world: SimpleNamespace, migrator: Any, platform: str
) -> None:
    convo = talk(world, platform)
    made = prepare(world)
    with pytest.raises(CaptionNotSupported):
        queue(world, convo, media=made, caption="Mira esto")
    assert nothing_written(migrator)
    assert queue(world, convo, media=made)[0].message_type == "IMAGE"  # sin pie, sí


def test_the_command_refuses_a_type_or_size_outside_the_channel_table(
    world: SimpleNamespace, migrator: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    convo, made = talk(world, "MESSENGER"), prepare(world, PDF)
    monkeypatch.setitem(limits.MEDIA_CAPS, "MESSENGER", {"IMAGE": 8 << 20})  # sin archivo
    with pytest.raises(MediaNotSupported):
        queue(world, convo, media=made)
    monkeypatch.setitem(limits.MEDIA_CAPS, "MESSENGER", {"DOCUMENT": made.size - 1})
    with pytest.raises(MediaNotSupported):
        queue(world, convo, media=made)
    assert nothing_written(migrator)


@pytest.mark.parametrize("platform", SOCIAL)
def test_the_route_queues_the_real_type_and_refuses_a_caption_with_400_before_storing(
    world: SimpleNamespace, agent: Client, migrator: Any, blobs: InMemoryStorage,
    clamd: FakeClamd, platform: str,
) -> None:  # fmt: skip
    convo = talk(world, platform).pk
    with_caption = upload(agent, convo, form(caption="Mira esto"))
    assert (with_caption.status_code, with_caption.json()["code"]) == (
        400, "CAPTION_NOT_SUPPORTED_BY_CHANNEL",
    )  # fmt: skip
    assert "Mira" not in with_caption.content.decode()
    assert clamd.bodies == [] and blobs.objects == {} and nothing_written(migrator)  # ni escaneado
    disguised = form(file=named(PNG_AS_PDF, "lista.pdf", "application/pdf"))
    queued = upload(agent, convo, disguised)  # el tipo sale del contenido, no del declarado
    assert (queued.status_code, queued.json()["message_type"]) == (202, "IMAGE")
    with tenant_scope(ctx(world.a)):
        assert File.objects.get().mime_type == "image/png"


def test_the_route_refuses_a_type_or_size_the_channel_does_not_take_before_storing(
    world: SimpleNamespace, agent: Client, migrator: Any, blobs: InMemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    convo = talk(world, "MESSENGER").pk
    monkeypatch.setitem(limits.MEDIA_CAPS, "MESSENGER", {"IMAGE": len(JPEG) - 1})
    big = upload(agent, convo)
    assert (big.status_code, big.json()["code"]) == (413, "MEDIA_TOO_LARGE")
    monkeypatch.setitem(limits.MEDIA_CAPS, "MESSENGER", {"IMAGE": 8 << 20})  # sin archivo
    paper = upload(agent, convo, form(file=named(PDF, "c.pdf", "application/pdf")))
    assert (paper.status_code, paper.json()["code"]) == (415, "MEDIA_TYPE_NOT_ALLOWED")
    assert blobs.objects == {} and nothing_written(migrator)


def test_another_organization_gets_the_same_404_and_nothing_is_read(
    world: SimpleNamespace, reads: list[int], blobs: InMemoryStorage, migrator: Any
) -> None:
    convo = talk(world, "INSTAGRAM").pk
    assert reply(upload(signed(world.luis), convo)) == NOT_FOUND  # de B
    raw = encode_multipart(B, form(caption="Mira"))
    assert reply(upload(signed(world.luis), convo, raw=raw)) == NOT_FOUND  # el pie no cambia nada
    assert reads == [] and blobs.objects == {} and nothing_written(migrator)


def test_a_replay_of_a_sent_attachment_returns_the_same_message(
    world: SimpleNamespace, agent: Client
) -> None:
    convo, sent = talk(world, "INSTAGRAM").pk, form()
    first = upload(agent, convo, sent)
    sent["file"] = named(JPEG)  # el mismo archivo otra vez
    again = upload(agent, convo, sent)
    assert (first.status_code, again.status_code) == (202, 200)
    assert first.json()["id"] == again.json()["id"]
    with tenant_scope(ctx(world.a)):
        assert Message.objects.filter(direction="OUTBOUND").count() == 1


def test_claim_media_never_carries_a_caption_for_social(world: SimpleNamespace) -> None:
    message, _ = queue(world, talk(world, "MESSENGER"))
    with tenant_scope(ctx(world.a)) as tenant:
        claim = commands.claim_outbound(tenant, message_id=message.pk)
    assert claim is not None and claim.media is not None
    assert claim.media.caption is None and claim.body == "Imagen"
