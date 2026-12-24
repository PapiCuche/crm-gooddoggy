"""MEDIA-04a (ADR-054 §3, §9): del webhook de Instagram o Messenger a un `message-media` `CLEAN`,
desde `FakeCDN` sin token y con la URL sellada. PostgreSQL real como `crm_app`."""

import logging
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.db import connection
from django.utils import timezone

from apps.conversations import credentials, ingress, media, scan, selectors
from apps.conversations.models import ChannelAccount, Message
from core import sealed, storage
from core.tenancy.scope import tenant_scope
from tests.logs import log_text
from tests.meta_sim import social, transport, webhooks
from tests.meta_sim.graph import TEST_TOKEN
from tests.meta_sim.social import (
    CDN_HOST,
    IG_ACCOUNT_ID,
    INSTAGRAM,
    MESSENGER,
    OTHER_ACCOUNT_ID,
    PAGE_ID,
    FakeCDN,
)  # fmt: skip
from tests.test_antivirus import FakeClamd
from tests.test_media_scan import clamd
from tests.test_memberships import ctx
from tests.test_message_media import FTYP, JPEG, Storage
from tests.test_meta_webhook import channel, post
from tests.test_social_schema import account

__all__ = ["channel", "clamd"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
PDF = b"%PDF-1.7\n" + bytes(40)
BODIES = {"image": JPEG, "audio": FTYP + b"M4A " + bytes(20), "video": FTYP + b"isom" + bytes(20),
          "file": PDF}  # fmt: skip
ROW = ("SELECT kind, download_status, failure_code, source_url_sealed IS NOT NULL, "
       "external_media_id FROM message_attachments")  # fmt: skip


@pytest.fixture
def cdn(orgs: dict[str, UUID], settings: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    settings.META_CDN_HOSTS, settings.MEDIA_PER_ORG = (".fbcdn.net",), 2
    fake, blobs = FakeCDN(), Storage()
    transport.install(monkeypatch, fake, CDN_HOST)
    monkeypatch.setattr(storage, "storage", lambda: blobs)
    accounts = {}
    for name, (platform, external) in {"fb": ("MESSENGER", PAGE_ID),
                                        "ig": ("INSTAGRAM", IG_ACCOUNT_ID)}.items():  # fmt: skip
        made = account(orgs["A"], platform, external)
        with tenant_scope(ctx(orgs["A"])) as tenant:
            stored = credentials.store(tenant, made.pk, TEST_TOKEN)
            ChannelAccount.objects.filter(pk=made.pk).update(
                status="CONNECTED", credential_id=stored.pk, last_healthcheck_at=timezone.now()
            )
        accounts[name] = made
    return SimpleNamespace(a=orgs["A"], b=orgs["B"], fake=fake, blobs=blobs, **accounts)


def send(
    net: social.Channel, *attachments: dict[str, Any], mid: str = "m_MEDIA1", to: str | None = None,
    **f: Any,
) -> None:  # fmt: skip
    event = social.message(net, mid=mid, attachments=list(attachments), account=to, **f)
    assert post(social.signed(net, event, entry_id=to)).status_code == 200
    ingress.process()


def item(kind: str, url: str) -> dict[str, Any]:
    return {"type": kind, "payload": {"url": url}}


def rows(migrator: DB) -> list[tuple[Any, ...]]:
    return migrator.execute(f"{ROW} ORDER BY created_at").fetchall()


def only(migrator: DB) -> UUID:
    ((pk,),) = migrator.execute("SELECT id FROM message_attachments").fetchall()
    return pk  # type: ignore[no-any-return]


@pytest.mark.parametrize("net", [MESSENGER, INSTAGRAM], ids=["messenger", "instagram"])
@pytest.mark.parametrize("kind", ["image", "audio", "video", "file"])
def test_each_kind_ends_done_and_clean_in_its_org_and_no_header_reaches_the_cdn(
    cdn: Any, migrator: DB, clamd: FakeClamd, net: social.Channel, kind: str
) -> None:
    send(net, item(kind, cdn.fake.url(kind, BODIES[kind])))
    pk = only(migrator)
    assert rows(migrator) == [(media.SOCIAL_KINDS[kind], "PENDING", None, True, None)]
    assert media.fetch(cdn.b, pk) == ("SKIPPED", None)  # de otra organización: ni se mira
    assert media.fetch(cdn.a, pk) == ("DONE", None)
    assert rows(migrator) == [(media.SOCIAL_KINDS[kind], "DONE", None, False, None)]
    assert cdn.fake.seen == [{"accept-encoding": "identity"}]  # ni `Authorization` ni nada más
    (file_id, org, purpose) = migrator.execute(
        "SELECT f.id, f.organization_id, f.purpose FROM files f JOIN message_attachments a "
        "ON a.file_id = f.id"
    ).fetchone()  # type: ignore[misc]
    assert (org, purpose) == (cdn.a, "message-media")
    assert scan.scan(cdn.a, file_id, 1)[0] == "CLEAN"
    with tenant_scope(ctx(cdn.a)):
        ((message_type, said),) = Message.objects.values_list("message_type", "body")
    assert message_type == "UNSUPPORTED" and said  # el tipo y la burbuja: MEDIA-04b


def test_only_the_first_media_is_taken_the_rest_is_counted_and_a_repeat_changes_nothing(
    cdn: Any, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    first, second = cdn.fake.url("a", JPEG), cdn.fake.url("b", PDF)
    caplog.set_level(logging.INFO)
    shared = {"type": "share", "payload": {"url": "https://example.com/p"}}
    send(INSTAGRAM, shared, item("image", first), item("file", second), text="mira")
    send(INSTAGRAM, item("image", first), item("file", second))  # Meta lo repite
    assert [r[:2] for r in rows(migrator)] == [("IMAGE", "PENDING")]
    (pk, value) = migrator.execute(
        "SELECT id, source_url_sealed FROM message_attachments"
    ).fetchone()  # type: ignore[misc]
    assert sealed.unseal(media.SEALED_URL, f"attachment:{cdn.a}:{pk}", value).decode() == first
    assert "'count': 1" in log_text(caplog) and "media.extra_attachments" in log_text(caplog)
    events = "SELECT count(*) FROM outbox_events WHERE event_type = 'message_attachment.pending'"
    assert migrator.execute(events).fetchone() == (1,)


@pytest.mark.parametrize(
    "fields",
    [{"attachments": [{"type": "story_mention", "payload": {"url": "U"}}, item("image", "U")]},
     {"attachments": [item("image", "U")], "reply_to": {"story": {"id": "1", "url": "U"}}},
     {"attachments": [{"type": t, "payload": {"url": "U"}} for t in ("share", "ig_reel")]},
     {"attachments": [{"type": "fallback"}]}, {"attachments": "image"}, {"text": "solo texto"}],
)  # fmt: skip
def test_stories_shares_fallbacks_and_text_create_no_attachment(
    cdn: Any, migrator: DB, fields: dict[str, Any]
) -> None:
    good = cdn.fake.url("x", JPEG)
    found: dict[str, Any] = {k: [dict(a, payload={"url": good}) if "payload" in a else a for a in v]
             if isinstance(v, list) else v for k, v in fields.items()}  # fmt: skip
    event = social.message(INSTAGRAM, mid="m_STORY1", **found)
    assert post(social.signed(INSTAGRAM, event)).status_code == 200
    ingress.process()
    assert rows(migrator) == [] and cdn.fake.seen == []


def test_a_malformed_attachment_type_is_skipped_and_the_next_media_is_taken(
    cdn: Any, migrator: DB
) -> None:
    bad = [{"type": t, "payload": {"url": "U"}} for t in (["story"], {"a": 1}, 7, None)]
    send(INSTAGRAM, *bad, item("image", cdn.fake.url("x", JPEG)))
    assert [r[:2] for r in rows(migrator)] == [("IMAGE", "PENDING")]


def test_with_the_list_empty_nothing_is_created_as_today(
    cdn: Any, migrator: DB, settings: Any
) -> None:
    settings.META_CDN_HOSTS = ()
    send(MESSENGER, item("image", cdn.fake.url("x", JPEG)))
    assert rows(migrator) == []


@pytest.mark.parametrize(
    "url",
    [f"https://{webhooks.MEDIA_HOST}/sim/image", "https://evilfbcdn.net/a",
     "http://x.fbcdn.net/a", "https://x.fbcdn.net:8443/a", "https://u@x.fbcdn.net/a", 7, None],
)  # fmt: skip
def test_a_url_outside_the_family_is_never_stored_nor_fetched_and_ends_host_not_allowed(
    cdn: Any, migrator: DB, url: Any
) -> None:
    send(MESSENGER, {"type": "image", "payload": {"url": url}})
    assert rows(migrator) == [("IMAGE", "FAILED", "HOST_NOT_ALLOWED", False, None)]
    assert media.fetch(cdn.a, only(migrator)) == ("SKIPPED", None)
    events = "SELECT count(*) FROM outbox_events WHERE event_type = 'message_attachment.pending'"
    assert migrator.execute(events).fetchone() == (0,) and cdn.fake.seen == []


def test_a_list_that_shrinks_after_the_webhook_stops_the_download(
    cdn: Any, migrator: DB, settings: Any
) -> None:
    send(MESSENGER, item("image", cdn.fake.url("x", JPEG)))
    settings.META_CDN_HOSTS = (".other.example",)
    assert media.fetch(cdn.a, only(migrator)) == ("HOST_NOT_ALLOWED", None)
    assert rows(migrator)[0][1:4] == ("FAILED", "HOST_NOT_ALLOWED", False) and cdn.fake.seen == []


@pytest.mark.parametrize(
    ("status", "end"), [(403, "EXPIRED"), (404, "EXPIRED"), (401, "UNAVAILABLE")]
)
def test_an_expired_url_ends_expired_once_visible_and_without_retries(
    cdn: Any, migrator: DB, status: int, end: str
) -> None:
    url = cdn.fake.url("gone", JPEG, expired=status == 403)
    if status != 403:
        cdn.fake.blobs.clear()
        cdn.fake.handle = lambda *a: (status, {}, b"")
    send(INSTAGRAM, item("image", url))
    pk = only(migrator)
    assert media.fetch(cdn.a, pk) == (end, None)
    assert media.fetch(cdn.a, pk) == ("SKIPPED", None) and len(cdn.fake.seen) <= 1
    expected = ("EXPIRED", None) if end == "EXPIRED" else ("FAILED", end)
    assert rows(migrator)[0][1:4] == (*expected, False)
    with tenant_scope(ctx(cdn.a)):
        (shown,) = selectors.attachments(
            list(Message.objects.values_list("pk", flat=True))
        ).values()
    assert shown["status"] == expected[0]


def test_a_server_error_retries_with_the_url_kept_sealed_and_a_huge_file_is_too_large(
    cdn: Any, migrator: DB
) -> None:
    send(MESSENGER, item("video", cdn.fake.url("v", FTYP + b"isom" + bytes((16 << 20) + 1))))
    assert media.fetch(cdn.a, only(migrator)) == ("TOO_LARGE", None)
    send(MESSENGER, item("image", cdn.fake.url("e", JPEG)), mid="m_MEDIA2")
    cdn.fake.handle = lambda *a: (503, {}, b"")
    pk = migrator.execute("SELECT id FROM message_attachments WHERE kind = 'IMAGE'").fetchone()[0]  # type: ignore[index]
    assert media.fetch(cdn.a, pk) == ("RETRY", 30)
    assert rows(migrator)[1][1:4] == ("PENDING", None, True)


@pytest.mark.parametrize(
    ("body", "end"),
    [(b"<html>", "TYPE_NOT_ALLOWED"), (PDF, "TYPE_MISMATCH"), (b"RIFF\0\1\0\0WEBPVP8 ", "DONE")],
)
def test_the_real_type_decides_and_a_disguised_file_is_never_stored(
    cdn: Any, migrator: DB, body: bytes, end: str
) -> None:
    send(INSTAGRAM, item("image", cdn.fake.url("x", body)))
    assert media.fetch(cdn.a, only(migrator)) == (end, None)
    assert (cdn.blobs.objects == {}) is (end != "DONE")  # el WebP del sticker es una imagen


def test_an_attachment_on_the_wrong_kind_of_account_is_never_downloaded(
    cdn: Any, migrator: DB
) -> None:
    send(MESSENGER, item("image", "https://evilfbcdn.net/x"))
    migrator.execute("DELETE FROM message_attachments")
    (pk,) = migrator.execute(  # el id de un medio de WhatsApp en un mensaje de Messenger
        "INSERT INTO message_attachments (id, organization_id, message_id, kind, "
        "external_media_id, download_status, attempts, created_at, updated_at) "
        "SELECT uuidv7(), organization_id, id, "
        "'IMAGE', '200000000000001', 'PENDING', 0, now(), now() FROM messages RETURNING id"
    ).fetchone()  # type: ignore[misc]
    assert media.fetch(cdn.a, pk) == ("SKIPPED", None) and cdn.fake.seen == []
    assert rows(migrator)[0][1:3] == ("FAILED", "CHANNEL_UNAVAILABLE")


def test_a_sealed_url_copied_to_another_row_or_org_never_opens_nor_reaches_the_network(
    cdn: Any, migrator: DB
) -> None:
    send(MESSENGER, item("image", cdn.fake.url("x", JPEG)))
    (stolen,) = migrator.execute("SELECT source_url_sealed FROM message_attachments").fetchone()  # type: ignore[misc]
    other = account(cdn.b, "MESSENGER", OTHER_ACCOUNT_ID)
    with tenant_scope(ctx(cdn.b)) as tenant:
        stored = credentials.store(tenant, other.pk, TEST_TOKEN)
        ChannelAccount.objects.filter(pk=other.pk).update(
            status="CONNECTED", credential_id=stored.pk, last_healthcheck_at=timezone.now()
        )
    send(MESSENGER, item("image", "https://evilfbcdn.net/x"), mid="m_B", to=OTHER_ACCOUNT_ID)
    send(MESSENGER, item("image", "https://evilfbcdn.net/x"), mid="m_A2")  # otra fila de A
    sql = ("INSERT INTO message_attachments (id, organization_id, message_id, kind, "
           "source_url_sealed, download_status, attempts, created_at, updated_at) SELECT "
           "uuidv7(), organization_id, id, 'IMAGE', %s, 'PENDING', 0, now(), now() FROM messages "
           "WHERE external_message_id = %s RETURNING id")  # fmt: skip
    migrator.execute("DELETE FROM message_attachments WHERE download_status = 'FAILED'")
    for org, mid in ((cdn.b, "m_B"), (cdn.a, "m_A2")):  # otra organización y otra fila de la misma
        (theirs,) = migrator.execute(sql, [stolen, mid]).fetchone()  # type: ignore[misc]
        assert media.fetch(org, theirs) == ("UNAVAILABLE", None) and cdn.fake.seen == []


def test_the_url_never_reaches_logs_audit_outbox_or_the_api_even_when_it_fails(
    cdn: Any, migrator: DB, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    url = cdn.fake.url("leak", JPEG)
    send(INSTAGRAM, item("image", url))
    send(INSTAGRAM, item("audio", cdn.fake.url("drop", b"x")), mid="m_MEDIA2")

    def boom(*_: Any, **__: Any) -> Any:
        raise OSError(f"falló {url}")

    monkeypatch.setattr(transport._Manager, "request", boom)
    for (pk,) in migrator.execute("SELECT id FROM message_attachments").fetchall():
        assert media.fetch(cdn.a, pk)[0] == "RETRY"
    dumped = str([migrator.execute(f"SELECT * FROM {t}").fetchall()  # noqa: S608
                  for t in ("audit_logs", "outbox_events", "files")])  # fmt: skip
    with tenant_scope(ctx(cdn.a)):
        api = str(selectors.attachments(list(Message.objects.values_list("pk", flat=True))))
    claim = media.Claim(UUID(int=1), UUID(int=2), "IMAGE", None, "", None, url.encode())
    for text in (log_text(caplog), caplog.text, dumped, api, repr(claim)):
        assert "SIMSIGNED" not in text and CDN_HOST not in text


def test_the_database_guards_the_source_for_every_role(cdn: Any, migrator: DB) -> None:
    send(MESSENGER, item("image", cdn.fake.url("x", JPEG)))
    pk = only(migrator)
    base = ("INSERT INTO message_attachments (id, organization_id, message_id, kind, "
            "external_media_id, source_url_sealed, download_status, failure_code, attempts, "
            "created_at, updated_at) SELECT uuidv7(), organization_id, message_id, 'IMAGE', %s, "
            "%s, %s, %s, 0, now(), now() FROM message_attachments WHERE id = %s")  # fmt: skip
    for shape in [("123456", b"\x01" * 40, "PENDING", None), (None, None, "PENDING", None),
                  (None, b"\x01" * 40, "FAILED", "HOST_NOT_ALLOWED"),
                  (None, None, "FAILED", "UNAVAILABLE"), ("123456", None, "FAILED",
                  "HOST_NOT_ALLOWED")]:  # fmt: skip
        with pytest.raises(psycopg.errors.CheckViolation):  # antes que el único por mensaje
            migrator.execute(base, [*shape, pk])
    with connection.cursor() as cursor, pytest.raises(Exception, match="permission denied"):
        with tenant_scope(ctx(cdn.a)):
            cursor.execute("UPDATE message_attachments SET source_url_sealed = NULL")
    with pytest.raises(psycopg.errors.CheckViolation):  # ni el dueño la cambia por otra
        migrator.execute("UPDATE message_attachments SET source_url_sealed = '\\x0102'")
    # La imagen anterior (rollback) cierra sin tocar la URL: la base la borra.
    with tenant_scope(ctx(cdn.a)), connection.cursor() as cursor:
        cursor.execute("UPDATE message_attachments SET download_status = 'FAILED', "
                       "failure_code = 'CHANNEL_UNAVAILABLE', updated_at = now()")  # fmt: skip
    assert rows(migrator) == [("IMAGE", "FAILED", "CHANNEL_UNAVAILABLE", False, None)]
