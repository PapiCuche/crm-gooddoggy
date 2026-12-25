"""MEDIA-05: el agente ve la imagen o el PDF que envió. `…/messages/{id}/file/url/` sirve el
archivo de un medio **saliente** con el mismo permiso, alcance, `shows_body` y 404 único que la
ruta de los adjuntos entrantes; la lista trae su `attachment`. PostgreSQL con `crm_app`; los
archivos los siembra el migrador (la base no ata `messages.file_id` al propósito)."""

import io
import logging
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import psycopg
import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core import storage
from core.storage.memory import InMemoryStorage
from tests.logs import log_text
from tests.test_authorization import give
from tests.test_conversations_api import BASE, UNAUTHENTICATED, crm, inbox, real_stack
from tests.test_conversations_messages_api import SEES, say
from tests.test_member_branch import DENIED
from tests.test_message_media_api import FILE, attach, blobs, url_of
from tests.test_self_context import NOT_FOUND, reply, signed

__all__ = ["blobs", "crm", "inbox", "real_stack"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
TYPES = {"IMAGE": "image/jpeg", "DOCUMENT": "application/pdf"}


def sent(
    migrator: DB, store: InMemoryStorage, inbox: SimpleNamespace, convo: UUID, kind: str = "IMAGE",
    mime: str | None = None, purpose: str = "message-media-out", scan: str = "CLEAN",
    org: UUID | None = None, blob: bool = True, **over: Any,
) -> SimpleNamespace:  # fmt: skip
    """Un medio saliente de ana con su archivo (y su blob, salvo `blob=False`)."""
    org = org or inbox.a
    file_id, mime = uuid4(), mime or TYPES[kind]
    key = storage.tenant_key(org, purpose, file_id)
    migrator.execute(FILE, [file_id, org, key, mime, "0" * 64, purpose, scan])
    if blob:
        store.put(key, io.BytesIO(b"x"), content_type=mime, content_length=1)
    fields = {
        "direction": "OUTBOUND", "message_type": kind, "sender_type": "USER",
        "sender_user_id": inbox.ana.pk if org == inbox.a else inbox.luis.pk,
        "delivery_status": "SENT", "client_message_id": uuid4(), "file_id": file_id,
    } | over  # fmt: skip
    message = say(org, convo, "Mira esto", **fields)
    return SimpleNamespace(pk=message.pk, file=file_id, key=key, convo=convo)


def file_url(convo: UUID, pk: UUID) -> str:
    return f"{BASE}{convo}/messages/{pk}/file/url/"


def found_of(client: Client, convo: UUID, pk: UUID) -> Any:
    return rows(client, convo)[str(pk)]


def rows(client: Client, convo: UUID) -> dict[str, Any]:
    found = client.get(f"{BASE}{convo}/messages/").json()["results"]
    return {r["id"]: r["attachment"] for r in found}


# ---- primero, lo que nunca se sirve ----


def test_every_case_but_its_own_clean_outbound_file_is_the_same_404(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage
) -> None:
    a, mine, sam = inbox.a, inbox.convs["vera"], inbox.convs["sam"]
    ana, vera = signed(inbox.ana), signed(inbox.vera)
    ok = sent(migrator, blobs, inbox, mine)
    assert reply(vera.get(file_url(mine, ok.pk))) == NOT_FOUND  # sin ver al cliente: tampoco
    give(a, inbox.m["vera"], SEES)
    assert vera.get(file_url(mine, ok.pk)).status_code == 200  # el caso bueno, para comparar
    other_org = sent(migrator, blobs, inbox, inbox.convs["b"], org=inbox.b)
    elsewhere = sent(migrator, blobs, inbox, sam)  # de sam: fuera del `OWN` de vera
    inbound = attach(migrator, a, mine)  # un adjunto entrante, por el id de su mensaje
    note = say(a, mine, "nota", direction="INTERNAL", message_type="NOTE", sender_type="USER",
               sender_user_id=inbox.ana.pk)  # fmt: skip
    text = say(a, mine, "hola", direction="OUTBOUND", sender_type="USER",
               sender_user_id=inbox.ana.pk, delivery_status="SENT")  # fmt: skip
    cases = {
        "desconocido": file_url(mine, uuid4()),
        "conversación desconocida": file_url(uuid4(), ok.pk),
        "de otra organización": file_url(inbox.convs["b"], other_org.pk),
        "de B por una conversación de A": file_url(mine, other_org.pk),
        "fuera del alcance": file_url(sam, elsewhere.pk),
        "de otra conversación": file_url(mine, elsewhere.pk),
        "un mensaje entrante": file_url(mine, inbound.message),
        "el id del adjunto entrante": file_url(mine, inbound.pk),
        "una nota": file_url(mine, note.pk),
        "un texto saliente": file_url(mine, text.pk),
        "el id del archivo": file_url(mine, ok.file),
    }
    for scan in ("PENDING", "INFECTED", "ERROR"):
        cases[f"antivirus {scan}"] = file_url(mine, sent(migrator, blobs, inbox, mine,
                                                         scan=scan).pk)  # fmt: skip
        made = sent(migrator, blobs, inbox, mine, "DOCUMENT", scan=scan)
        cases[f"PDF antivirus {scan}"] = file_url(mine, made.pk)
    for purpose in ("message-media", "quote-pdf"):  # un blob entrante u otro, nunca
        cases[purpose] = file_url(mine, sent(migrator, blobs, inbox, mine, purpose=purpose).pk)
    for mime in ("text/html", "image/svg+xml", "image/webp", "audio/ogg"):  # fuera de `TYPES`
        cases[mime] = file_url(mine, sent(migrator, blobs, inbox, mine, mime=mime).pk)
    made = sent(migrator, blobs, inbox, mine, mime="application/pdf")  # no casa con el mensaje
    cases["una imagen con un PDF"] = file_url(mine, made.pk)
    phone: dict[str, Any] = {"origin": "PHONE_APP", "sender_type": "BUSINESS_APP",
             "sender_user_id": None, "client_message_id": None, "edits": []}  # fmt: skip
    cases["del teléfono"] = file_url(mine, sent(migrator, blobs, inbox, mine, **phone).pk)
    gone = sent(migrator, blobs, inbox, mine, **phone, revoked_at=timezone.now())
    cases["eliminado en el teléfono"] = file_url(mine, gone.pk)
    cases["sin blob (purgado)"] = file_url(mine, sent(migrator, blobs, inbox, mine, blob=False).pk)
    for case, url in cases.items():
        assert reply(vera.get(url)) == NOT_FOUND, case
        assert reply(vera.get(url + "?disposition=inline")) == NOT_FOUND, case
        if case not in ("fuera del alcance", "de otra conversación"):
            assert reply(ana.get(url)) == NOT_FOUND, case  # ni con todo el alcance
    assert reply(ana.get(url_of(mine, ok.pk))) == NOT_FOUND  # la ruta entrante no lo sirve
    assert reply(signed(inbox.bea).get(file_url(mine, ok.pk))) == DENIED  # sin el permiso: 403
    assert reply(signed(inbox.bea).get(file_url(mine, uuid4()))) == DENIED  # sin mirar nada
    assert reply(Client().get(file_url(mine, ok.pk))) == UNAUTHENTICATED
    assert reply(signed(inbox.luis).get(file_url(mine, ok.pk))) == NOT_FOUND  # de B, no de A


def test_an_unknown_disposition_is_the_same_400_before_looking(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage
) -> None:
    convo, ana = inbox.convs["ana"], signed(inbox.ana)
    ok = sent(migrator, blobs, inbox, convo)
    other = sent(migrator, blobs, inbox, inbox.convs["b"], org=inbox.b)
    urls = (file_url(convo, ok.pk), file_url(convo, uuid4()), file_url(inbox.convs["b"], other.pk))
    first, *rest = [reply(ana.get(url + "?disposition=evil")) for url in urls]
    assert first[0] == 400 and all(body == first for body in rest)
    assert reply(signed(inbox.bea).get(file_url(convo, ok.pk) + "?disposition=evil")) == DENIED


def test_a_storage_outage_is_not_hidden_as_a_404(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    convo = inbox.convs["ana"]
    ok = sent(migrator, blobs, inbox, convo)

    def down(key: str) -> None:
        raise ConnectionError("almacén caído")

    monkeypatch.setattr(blobs, "head", down)
    client = Client(raise_request_exception=False)
    client.cookies = signed(inbox.ana).cookies
    response = client.get(file_url(convo, ok.pk))
    assert response.status_code == 500 and "url" not in response.content.decode()


# ---- lo que sí se sirve ----


@pytest.mark.parametrize(("kind", "mime", "asked", "wanted", "name"), [
    ("IMAGE", "image/jpeg", "", "attachment", "image.jpg"),
    ("IMAGE", "image/jpeg", "?disposition=inline", "inline", "image.jpg"),
    ("IMAGE", "image/png", "?disposition=inline", "inline", "image.png"),
    ("IMAGE", "image/png", "?disposition=attachment", "attachment", "image.png"),
    ("DOCUMENT", "application/pdf", "", "attachment", "documento.pdf"),
    ("DOCUMENT", "application/pdf", "?disposition=inline", "attachment", "documento.pdf"),
])  # fmt: skip
def test_the_url_is_short_private_typed_and_inline_only_for_an_image(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage,
    kind: str, mime: str, asked: str, wanted: str, name: str,
) -> None:  # fmt: skip
    convo = inbox.convs["ana"]
    made = sent(migrator, blobs, inbox, convo, kind, mime, delivery_status="FAILED")  # también
    response = signed(inbox.ana).get(file_url(convo, made.pk) + asked)
    assert response.status_code == 200, response.content
    assert response["Cache-Control"] == "private, no-store"
    assert response["X-Content-Type-Options"] == "nosniff"
    body = response.json()
    assert set(body) == {"url", "expires_at"}
    query = parse_qs(urlsplit(body["url"]).query)
    assert f"{urlsplit(body['url']).netloc}{urlsplit(body['url']).path}" == made.key
    assert query["type"] == [mime] and query["expires"] == ["60"]
    assert query["cache"] == ["private, no-store"]
    assert query["disposition"] == [f"{wanted}; filename=\"{name}\"; filename*=UTF-8''{name}"]
    assert "evil" not in response.content.decode()  # nunca el nombre guardado


def test_the_signed_url_never_reaches_the_logs(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage, caplog: pytest.LogCaptureFixture
) -> None:
    convo = inbox.convs["ana"]
    made = sent(migrator, blobs, inbox, convo)
    with caplog.at_level(logging.DEBUG):
        url = signed(inbox.ana).get(file_url(convo, made.pk)).json()["url"]
    text = log_text(caplog)
    assert "http.request.completed" in text
    for leaked in (url, "memory://", "filename", str(made.file), "org/"):
        assert leaked not in text, leaked


# ---- la lista ----


def test_the_list_describes_the_outbound_file_by_its_message_and_offers_only_what_the_url_serves(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage
) -> None:
    convo = inbox.convs["vera"]
    image = sent(migrator, blobs, inbox, convo, delivery_status="FAILED")
    pdf = sent(migrator, blobs, inbox, convo, "DOCUMENT")
    dirty = sent(migrator, blobs, inbox, convo, scan="INFECTED")
    smuggled = sent(migrator, blobs, inbox, convo, purpose="message-media")
    text = say(inbox.a, convo, "hola", direction="OUTBOUND", sender_type="USER",
               sender_user_id=inbox.ana.pk, delivery_status="SENT")  # fmt: skip
    response = signed(inbox.ana).get(f"{BASE}{convo}/messages/")
    found = {r["id"]: r["attachment"] for r in response.json()["results"]}
    assert found[str(image.pk)] == {
        "id": str(image.pk), "kind": "IMAGE", "status": "DONE", "mime_type": "image/jpeg",
        "size_bytes": 1234, "scan_status": "CLEAN", "available": True, "failure_code": None,
        "inline": True,
    }  # fmt: skip  # un envío `FAILED` también: es el archivo que subió la persona
    assert found[str(pdf.pk)]["kind"] == "DOCUMENT" and found[str(pdf.pk)]["available"] is True
    assert (found[str(dirty.pk)]["scan_status"], found[str(dirty.pk)]["available"]) == (
        "INFECTED", False,
    )  # fmt: skip
    mixed = sent(migrator, blobs, inbox, convo, mime="application/pdf")  # sin casar: no se ofrece
    assert found_of(signed(inbox.ana), convo, mixed.pk)["available"] is False
    echo = sent(migrator, blobs, inbox, convo, origin="PHONE_APP", sender_type="BUSINESS_APP",
                sender_user_id=None, client_message_id=None)  # fmt: skip
    assert found_of(signed(inbox.ana), convo, echo.pk) is None  # su medio va en su adjunto
    assert found[str(smuggled.pk)] is None  # un archivo de otro propósito ni se describe
    assert found[str(text.pk)] is None
    for hidden in (str(image.file), "org/", "evil.html", "message-media-out"):
        assert hidden not in response.content.decode(), hidden
    assert rows(signed(inbox.vera), convo)[str(image.pk)]["available"] is False  # sin el contacto
    give(inbox.a, inbox.m["vera"], SEES)
    assert rows(signed(inbox.vera), convo)[str(image.pk)]["available"] is True


def test_outbound_files_cost_one_more_query_per_page_whatever_their_number(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage
) -> None:
    convo, ana = inbox.convs["ana"], signed(inbox.ana)
    attach(migrator, inbox.a, convo)
    with CaptureQueriesContext(connection) as before:
        ana.get(f"{BASE}{convo}/messages/")
    sent(migrator, blobs, inbox, convo)
    with CaptureQueriesContext(connection) as one:
        ana.get(f"{BASE}{convo}/messages/")
    for kind in ("IMAGE", "DOCUMENT", "IMAGE", "DOCUMENT"):
        sent(migrator, blobs, inbox, convo, kind)
    with CaptureQueriesContext(connection) as five:
        assert len(ana.get(f"{BASE}{convo}/messages/").json()["results"]) == 6
    assert len(one) == len(before) + 1 and len(five) == len(one)
