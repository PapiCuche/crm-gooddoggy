"""MEDIA-04b (ADR-054 §3, C4, C8): el medio de Instagram o Messenger en el chat. Del webhook al tipo
del mensaje (la clase del adjunto, nunca el texto del payload), y del adjunto bajado a la lista y a
la URL firmada con las reglas de siempre (`CLEAN`, permiso, alcance, `contacts.view`, el mismo 404).
`FakeCDN` sin token, antivirus falso y PostgreSQL real como `crm_app`."""

import base64
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from apps.conversations import commands, ingress, media, scan
from apps.conversations.models import Conversation, Message
from core import sealed
from core.tenancy.scope import tenant_scope
from tests.meta_sim import send_webhook, webhooks
from tests.meta_sim.graph import EICAR_PDF
from tests.meta_sim.social import CDN_HOST, INSTAGRAM, MESSENGER
from tests.test_authorization import give
from tests.test_conversations_api import BASE, crm, real_stack
from tests.test_conversations_messages_api import SEES
from tests.test_media_views import totals
from tests.test_memberships import ctx
from tests.test_message_media import JPEG
from tests.test_meta_webhook import post
from tests.test_self_context import NOT_FOUND, reply, signed
from tests.test_social_media import BODIES, PDF, cdn, channel, clamd, item, send

__all__ = ["cdn", "channel", "clamd", "crm", "real_stack"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "clamd")  # antivirus falso: EICAR, `INFECTED`
DB = psycopg.Connection[Any]
PHRASES = {
    "image": ("IMAGE", "Imagen recibida"), "audio": ("AUDIO", "Audio recibido"),
    "video": ("VIDEO", "Video recibido"), "file": ("DOCUMENT", "Archivo recibido"),
}  # fmt: skip
ROW = ("SELECT m.message_type, m.body, a.kind, a.download_status, a.failure_code, a.file_id "
       "FROM messages m LEFT JOIN message_attachments a ON a.message_id = m.id "
       "WHERE m.external_message_id = %s")  # fmt: skip


def row(migrator: DB, mid: str = "m_MEDIA1") -> tuple[Any, ...]:
    found = migrator.execute(ROW, [mid]).fetchall()
    assert len(found) == 1, found
    return found[0]  # type: ignore[no-any-return]


def attachment_of(migrator: DB, mid: str = "m_MEDIA1") -> UUID:
    sql = ("SELECT a.id FROM message_attachments a JOIN messages m ON m.id = a.message_id "
           "WHERE m.external_message_id = %s")  # fmt: skip
    return migrator.execute(sql, [mid]).fetchone()[0]  # type: ignore[index,no-any-return]


def ready(cdn: Any, migrator: DB, mid: str = "m_MEDIA1") -> UUID:
    """Bajado y con el veredicto del antivirus (falso: EICAR es `INFECTED`, lo demás `CLEAN`)."""
    pk = attachment_of(migrator, mid)
    assert media.fetch(cdn.a, pk) == ("DONE", None)
    (file_id,) = migrator.execute(
        "SELECT file_id FROM message_attachments WHERE id = %s", [pk]
    ).fetchone()  # type: ignore[misc]
    assert scan.scan(cdn.a, file_id, 1)[0] in ("CLEAN", "INFECTED")
    return pk


def conversation(cdn: Any) -> UUID:
    with tenant_scope(ctx(cdn.a)):
        return Conversation.objects.get().pk  # type: ignore[no-any-return]


@pytest.mark.parametrize("net", [MESSENGER, INSTAGRAM], ids=["messenger", "instagram"])
@pytest.mark.parametrize("kind", list(PHRASES))
def test_each_kind_takes_the_type_of_its_attachment_with_the_fixed_phrase(
    cdn: Any, migrator: DB, net: Any, kind: str
) -> None:
    send(net, item(kind, cdn.fake.url(kind, BODIES[kind])))
    wanted, phrase = PHRASES[kind]
    assert row(migrator) == (wanted, phrase, wanted, "PENDING", None, None)
    ready(cdn, migrator)  # el tipo real (magic bytes) es el de su clase: queda `DONE`
    assert row(migrator)[:4] == (wanted, phrase, wanted, "DONE")


def test_the_media_decides_the_phrase_even_after_a_share_and_text_still_wins(
    cdn: Any, migrator: DB
) -> None:
    shared = {"type": "share", "payload": {"url": "https://example.com/p"}}
    send(INSTAGRAM, shared, item("image", cdn.fake.url("a", JPEG)))
    assert row(migrator)[:3] == ("IMAGE", "Imagen recibida", "IMAGE")
    send(INSTAGRAM, item("image", cdn.fake.url("b", JPEG)), mid="m_TEXT", text="mira este collar")
    assert row(migrator, "m_TEXT")[:4] == ("TEXT", "mira este collar", "IMAGE", "PENDING")
    send(INSTAGRAM, item("image", cdn.fake.url("c", JPEG)), mid="m_BLANK", text=" ​ ")
    assert row(migrator, "m_BLANK")[:3] == ("IMAGE", "Imagen recibida", "IMAGE")  # nada visible


@pytest.mark.parametrize(
    ("attachments", "attached"),
    [([item("image", "https://evilfbcdn.net/a")], ("IMAGE", "FAILED", "HOST_NOT_ALLOWED")),
     ([item("audio", "http://x.fbcdn.net/a")], ("AUDIO", "FAILED", "HOST_NOT_ALLOWED")),
     ([{"type": "ig_reel", "payload": {"url": "U"}}], (None, None, None)),
     ([{"type": "story_mention", "payload": {"url": "U"}}, item("image", "U")],
      (None, None, None))],
)  # fmt: skip
def test_without_a_valid_attachment_the_message_stays_unsupported_with_its_label(
    cdn: Any, migrator: DB, attachments: list[dict[str, Any]], attached: tuple[Any, ...]
) -> None:
    good = cdn.fake.url("x", JPEG)
    fixed = [dict(a, payload={"url": good}) if a.get("payload") == {"url": "U"} else a
             for a in attachments]  # fmt: skip
    send(INSTAGRAM, *fixed)
    (kind, body, *rest) = row(migrator)
    assert kind == "UNSUPPORTED" and body and tuple(rest[:3]) == attached


def test_with_the_cdn_list_empty_nothing_changes_from_today(
    cdn: Any, migrator: DB, settings: Any
) -> None:
    settings.META_CDN_HOSTS = ()  # apagado (C6)
    send(MESSENGER, item("image", cdn.fake.url("x", JPEG)))
    assert row(migrator) == ("UNSUPPORTED", "Imagen recibida", None, None, None, None)


def test_a_file_that_says_image_but_is_a_pdf_never_shows_as_an_image_nor_as_a_file(
    cdn: Any, migrator: DB, crm: SimpleNamespace
) -> None:
    """Condición de la revisión: nunca un adjunto `DONE` de otra clase que su mensaje."""
    send(INSTAGRAM, item("image", cdn.fake.url("x", PDF)))
    pk = attachment_of(migrator)
    assert media.fetch(cdn.a, pk) == ("TYPE_MISMATCH", None)
    assert row(migrator) == ("IMAGE", "Imagen recibida", "IMAGE", "FAILED", "TYPE_MISMATCH", None)
    assert migrator.execute("SELECT count(*) FROM files").fetchone() == (0,)
    assert cdn.blobs.objects == {}
    convo = conversation(cdn)
    shown = signed(crm.ana).get(f"{BASE}{convo}/messages/").json()["results"][0]
    assert shown["message_type"] == "IMAGE" and shown["attachment"] == {
        "id": str(pk), "kind": "IMAGE", "status": "FAILED", "mime_type": None,
        "size_bytes": None, "scan_status": None, "available": False,
        "failure_code": "TYPE_MISMATCH", "inline": False,
    }  # fmt: skip
    assert reply(signed(crm.ana).get(f"{BASE}{convo}/attachments/{pk}/url/")) == NOT_FOUND


@pytest.mark.parametrize(
    ("social", "message_type"),
    [(("IMAGE", "URL"), "UNSUPPORTED"), (("IMAGE", "URL"), "AUDIO"), (("IMAGE", None), "IMAGE"),
     (("DOCUMENT", "URL"), "IMAGE"), (("FILE", "URL"), "DOCUMENT"), (("NOTE", "URL"), "NOTE")],
)  # fmt: skip
def test_the_command_refuses_a_type_that_is_not_the_one_of_its_attachment(
    cdn: Any, migrator: DB, social: tuple[str, str | None], message_type: str
) -> None:
    send(INSTAGRAM, item("image", cdn.fake.url("x", JPEG)))  # la identidad y el contacto
    with tenant_scope(ctx(cdn.a)):
        first = Message.objects.select_related("conversation").get()
        url = cdn.fake.url("y", JPEG) if social[1] else None
        with pytest.raises(ValueError):
            commands.record_inbound(
                ctx(cdn.a), contact_id=first.conversation.contact_id,
                channel_account_id=first.channel_account_id, external_message_id="m_BAD",
                body="Imagen recibida", message_type=message_type,
                contact_identity_id=first.conversation.contact_identity_id,
                social_media=(social[0], url),
            )  # fmt: skip
    assert migrator.execute("SELECT count(*) FROM messages").fetchone() == (1,)
    assert migrator.execute("SELECT count(*) FROM message_attachments").fetchone() == (1,)


def leaks(text: str, migrator: DB) -> None:
    """Ni la URL de la CDN, ni su firma, ni lo sellado (en ninguna codificación) llegan."""
    for (value,) in migrator.execute("SELECT source_url_sealed FROM message_attachments"):
        if value is not None:
            raw = bytes(value)
            for form in (raw.hex(), base64.b64encode(raw).decode(), raw[3:19].hex()):
                assert form not in text
    for hidden in (CDN_HOST, "fbcdn", "SIMSIGNED", "oh=", "source_url"):
        assert hidden not in text, hidden


def test_a_clean_social_image_is_listed_and_served_inline_once_counted_and_never_leaks(
    cdn: Any, migrator: DB, crm: SimpleNamespace
) -> None:
    send(INSTAGRAM, item("image", cdn.fake.url("x", JPEG)))
    convo, pk = conversation(cdn), attachment_of(migrator)
    ana = signed(crm.ana)
    pending = ana.get(f"{BASE}{convo}/messages/")
    assert pending.json()["results"][0]["attachment"]["available"] is False
    leaks(pending.content.decode(), migrator)  # con la URL aún sellada en la fila
    assert reply(ana.get(f"{BASE}{convo}/attachments/{pk}/url/")) == NOT_FOUND
    pk = ready(cdn, migrator)
    listed = ana.get(f"{BASE}{convo}/messages/")
    shown = listed.json()["results"][0]
    assert shown["message_type"] == "IMAGE" and shown["body"] == "Imagen recibida"
    assert {k: shown["attachment"][k] for k in ("kind", "status", "scan_status", "available",
            "inline", "mime_type")} == {"kind": "IMAGE", "status": "DONE", "scan_status": "CLEAN",
                                        "available": True, "inline": True,
                                        "mime_type": "image/jpeg"}  # fmt: skip
    leaks(listed.content.decode(), migrator)
    before = totals(migrator, cdn.a)
    served = ana.get(f"{BASE}{convo}/attachments/{pk}/url/?disposition=inline")
    assert served.status_code == 200 and served["Cache-Control"] == "private, no-store"
    assert "inline" in served.json()["url"] and "image.jpg" in served.json()["url"]
    leaks(served.content.decode(), migrator)
    assert totals(migrator, cdn.a) == {**before, "IMAGE": before.get("IMAGE", 0) + 1}  # C8


def test_every_other_reader_gets_the_same_404_and_none_of_them_is_counted(
    cdn: Any, migrator: DB, crm: SimpleNamespace
) -> None:
    send(MESSENGER, item("audio", cdn.fake.url("x", BODIES["audio"])))
    convo, pk = conversation(cdn), ready(cdn, migrator)
    url = f"{BASE}{convo}/attachments/{pk}/url/"
    vera = signed(crm.vera)  # sin asignar: la ve, pero sin `contacts.view` sobre su contacto
    assert reply(vera.get(url)) == NOT_FOUND
    assert reply(signed(crm.luis).get(url)) == NOT_FOUND  # de otra organización
    assert reply(signed(crm.ana).get(f"{BASE}{convo}/attachments/{uuid4()}/url/")) == NOT_FOUND
    give(crm.a, crm.m["vera"], SEES)
    assert vera.get(url).status_code == 200  # el caso bueno, para comparar
    migrator.execute("UPDATE conversations SET assigned_user_id = %s WHERE id = %s",
                     [crm.sam.pk, convo])  # fmt: skip  # de sam: fuera del alcance de vera
    assert reply(vera.get(url)) == NOT_FOUND
    assert totals(migrator, cdn.a) == {"AUDIO": 1}  # solo la URL emitida


def test_an_infected_or_unscanned_social_file_is_never_offered_nor_served(
    cdn: Any, migrator: DB, crm: SimpleNamespace
) -> None:
    send(INSTAGRAM, item("file", cdn.fake.url("eicar", EICAR_PDF)))
    send(INSTAGRAM, item("image", cdn.fake.url("x", JPEG)), mid="m_WAIT")
    infected = ready(cdn, migrator)
    waiting = attachment_of(migrator, "m_WAIT")
    assert media.fetch(cdn.a, waiting) == ("DONE", None)  # bajado, sin veredicto todavía
    convo, ana = conversation(cdn), signed(crm.ana)
    found = ana.get(f"{BASE}{convo}/messages/").json()["results"]
    rows = {r["body"]: r["attachment"] for r in found}
    assert (rows["Archivo recibido"]["scan_status"], rows["Archivo recibido"]["available"]) == (
        "INFECTED", False)  # fmt: skip
    assert (rows["Imagen recibida"]["scan_status"], rows["Imagen recibida"]["available"]) == (
        "PENDING", False)  # fmt: skip
    for pk in (infected, waiting):
        for query in ("", "?disposition=inline"):
            assert reply(ana.get(f"{BASE}{convo}/attachments/{pk}/url/{query}")) == NOT_FOUND
    assert totals(migrator, cdn.a) == {}


@pytest.mark.parametrize("kind", list(PHRASES))
def test_the_dev_webhook_sender_attaches_a_cdn_url_of_each_kind(
    cdn: Any, migrator: DB, kind: str
) -> None:
    """`send_webhook --attach` (owner steps de MEDIA-04b): la forma de Meta, sin texto."""
    found = send_webhook.delivery("instagram", None, attach=kind)
    assert post(webhooks.deliver(found.body)).status_code == 200
    ingress.process()
    ((pk, value, wanted, body),) = migrator.execute(
        "SELECT a.id, a.source_url_sealed, m.message_type, m.body FROM message_attachments a "
        "JOIN messages m ON m.id = a.message_id"
    ).fetchall()
    url = sealed.unseal(media.SEALED_URL, f"attachment:{cdn.a}:{pk}", value).decode()
    assert url.startswith(f"https://{CDN_HOST}/sim/{kind}?") and (wanted, body) == PHRASES[kind]
