"""F7-09a2: los adjuntos en la lectura de mensajes y `…/attachments/{id}/url/` (la URL firmada).
Middleware, sesión, motor de autorización y PostgreSQL con el rol `crm_app`; los adjuntos se
siembran como el migrador por la máquina de estados real (`0021`, `0022`)."""

import datetime as dt
import logging
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import boto3
import psycopg
import pytest
from botocore.config import Config
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.conversations import media
from apps.conversations.media import EXTENSIONS
from core import storage
from core.storage.memory import InMemoryStorage
from core.storage.s3 import S3CompatibleStorage
from tests.logs import log_text
from tests.test_authorization import give
from tests.test_conversations_api import BASE, UNAUTHENTICATED, crm, inbox, real_stack
from tests.test_conversations_messages_api import SEES, say
from tests.test_member_branch import DENIED
from tests.test_self_context import NOT_FOUND, reply, signed

__all__ = ["crm", "inbox", "real_stack"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
KINDS = {
    "IMAGE": "image/jpeg", "STICKER": "image/webp", "AUDIO": "audio/ogg", "VIDEO": "video/mp4",
    "DOCUMENT": "application/pdf",
}  # fmt: skip
FILE = (
    "INSERT INTO files (id, organization_id, storage_key, original_name, mime_type, size_bytes, "
    "sha256, purpose, scan_status) VALUES (%s, %s, %s, 'evil.html', %s, 1234, %s, %s, %s)"
)


def attach(
    migrator: DB, org: UUID, convo: UUID, status: str = "DONE", kind: str = "IMAGE",
    mime: str | None = None, purpose: str = "message-media", scan: str = "CLEAN",
    failure: str = "TOO_LARGE", **over: Any,
) -> SimpleNamespace:  # fmt: skip
    """Un mensaje entrante (u `over`) con su adjunto, llevado a `status` por las transiciones
    permitidas."""
    message = say(org, convo, "Imagen recibida", **({"message_type": "UNSUPPORTED"} | over))
    pk, attempt, run = uuid4(), uuid4(), migrator.execute
    run("INSERT INTO message_attachments (id, organization_id, message_id, kind, "
        "external_media_id, download_status, attempts, created_at, updated_at) VALUES "
        "(%s, %s, %s, %s, '900000000000009', 'PENDING', 0, now(), now())",
        [pk, org, message.pk, kind])  # fmt: skip
    if status == "FAILED":
        run("UPDATE message_attachments SET download_status = 'FAILED', "
            "failure_code = %s WHERE id = %s", [failure, pk])  # fmt: skip
    if status in ("DOWNLOADING", "DONE", "EXPIRED"):
        run("UPDATE message_attachments SET download_status = 'DOWNLOADING', attempts = 1, "
            "attempt_id = %s, lease_until = now() + interval '5 minutes' WHERE id = %s",
            [attempt, pk])  # fmt: skip
    if status == "EXPIRED":
        run("UPDATE message_attachments SET download_status = 'EXPIRED' WHERE id = %s", [pk])
    if status == "DONE":
        key = storage.tenant_key(org, purpose, attempt)
        run(FILE, [attempt, org, key, mime or KINDS[kind], "0" * 64, purpose, scan])
        run("UPDATE message_attachments SET download_status = 'DONE', file_id = %s "
            "WHERE id = %s", [attempt, pk])  # fmt: skip
    return SimpleNamespace(pk=pk, message=message.pk, attempt=attempt, convo=convo)


def not_inbound(migrator: DB, inbox: SimpleNamespace, convo: UUID) -> dict[str, SimpleNamespace]:
    """Adjuntos `DONE` y `CLEAN` en una nota y en un saliente: la aplicación no los crea (solo SQL
    del migrador), y la lista y la URL tampoco los sirven (`selectors.SERVED`)."""
    user = {"sender_type": "USER", "sender_user_id": inbox.ana.pk}
    note = {"direction": "INTERNAL", "message_type": "NOTE", **user}
    out = {"direction": "OUTBOUND", "message_type": "TEXT", "delivery_status": "SENT", **user}
    return {
        "de una nota": attach(migrator, inbox.a, convo, **note),
        "de un saliente": attach(migrator, inbox.a, convo, **out),
    }


def url_of(convo: UUID, pk: UUID) -> str:
    return f"{BASE}{convo}/attachments/{pk}/url/"


@pytest.fixture
def blobs(monkeypatch: pytest.MonkeyPatch) -> InMemoryStorage:
    store = InMemoryStorage()
    monkeypatch.setattr(storage, "storage", lambda: store)
    return store


def test_the_message_list_shows_kind_state_real_type_and_size_and_nothing_else(
    inbox: SimpleNamespace, migrator: DB
) -> None:
    convo = inbox.convs["vera"]
    say(inbox.a, convo, "hola")
    ready = attach(migrator, inbox.a, convo)
    waiting = attach(migrator, inbox.a, convo, "PENDING", "AUDIO")
    unscanned = attach(migrator, inbox.a, convo, "DONE", "VIDEO", scan="PENDING")
    smuggled = attach(migrator, inbox.a, convo, purpose="quote-pdf", mime="application/pdf")
    response = signed(inbox.ana).get(f"{BASE}{convo}/messages/")
    rows = {r["id"]: r["attachment"] for r in response.json()["results"]}
    assert sorted(rows.values(), key=str)[0] is None  # el texto, sin adjunto
    assert rows[str(ready.message)] == {
        "id": str(ready.pk), "kind": "IMAGE", "status": "DONE", "mime_type": "image/jpeg",
        "size_bytes": 1234, "scan_status": "CLEAN", "available": True, "failure_code": None,
        "inline": True,
    }  # fmt: skip
    assert rows[str(waiting.message)] == {
        "id": str(waiting.pk), "kind": "AUDIO", "status": "PENDING", "mime_type": None,
        "size_bytes": None, "scan_status": None, "available": False, "failure_code": None,
        "inline": False,
    }  # fmt: skip
    assert rows[str(unscanned.message)]["mime_type"] == "video/mp4"
    assert rows[str(unscanned.message)]["inline"] is False  # MEDIA-09: sin `MEDIA_INLINE_VIDEO`
    assert rows[str(unscanned.message)]["available"] is False  # antivirus `PENDING`: no
    for verdict in ("PENDING", "INFECTED", "ERROR"):  # F7-15: dice por qué, y no se ofrece
        made = attach(migrator, inbox.a, convo, scan=verdict)
        shown = signed(inbox.ana).get(f"{BASE}{convo}/messages/").json()["results"]
        (row,) = [r["attachment"] for r in shown if r["id"] == str(made.message)]
        assert (row["scan_status"], row["available"]) == (verdict, False), verdict
    assert rows[str(smuggled.message)] | {"id": None} == {
        "id": None, "kind": "IMAGE", "status": "DONE", "mime_type": None, "size_bytes": None,
        "scan_status": None, "available": False, "failure_code": None, "inline": False,
    }  # fmt: skip  # el archivo de otro propósito ni se describe
    text = response.content.decode()
    for hidden in ("900000000000009", "org/", "evil.html", str(ready.attempt), "quote-pdf"):
        assert hidden not in text, hidden
    vera = signed(inbox.vera)  # su conversación, sin ver al cliente: describe, no ofrece
    seen = {
        r["id"]: r["attachment"] for r in vera.get(f"{BASE}{convo}/messages/").json()["results"]
    }
    assert seen[str(ready.message)]["available"] is False
    give(inbox.a, inbox.m["vera"], SEES)
    seen = {
        r["id"]: r["attachment"] for r in vera.get(f"{BASE}{convo}/messages/").json()["results"]
    }
    assert seen[str(ready.message)]["available"] is True


def test_media_typed_and_older_unsupported_messages_list_alike_and_only_inbound_is_available(
    inbox: SimpleNamespace, migrator: DB
) -> None:
    convo = inbox.convs["ana"]
    old = attach(migrator, inbox.a, convo)  # de antes de F7-09a2b: `UNSUPPORTED` con adjunto
    typed = attach(migrator, inbox.a, convo, kind="AUDIO", message_type="AUDIO")
    others = not_inbound(migrator, inbox, convo)
    found = signed(inbox.ana).get(f"{BASE}{convo}/messages/").json()["results"]
    rows = {r["id"]: r for r in found}
    assert rows[str(old.message)]["message_type"] == "UNSUPPORTED"
    assert rows[str(typed.message)]["message_type"] == "AUDIO"
    for made in (old, typed):
        assert rows[str(made.message)]["attachment"]["available"] is True
    for case, made in others.items():  # el mismo archivo servible, pero no es de un entrante
        shown = rows[str(made.message)]["attachment"]
        assert (shown["status"], shown["available"]) == ("DONE", False), case


def test_attachments_cost_two_queries_per_page_whatever_their_number(
    inbox: SimpleNamespace, migrator: DB
) -> None:
    convo, ana = inbox.convs["ana"], signed(inbox.ana)
    attach(migrator, inbox.a, convo)
    with CaptureQueriesContext(connection) as one:
        ana.get(f"{BASE}{convo}/messages/")
    for kind in ("AUDIO", "VIDEO", "STICKER"):
        attach(migrator, inbox.a, convo, kind=kind)
    with CaptureQueriesContext(connection) as four:
        assert len(ana.get(f"{BASE}{convo}/messages/").json()["results"]) == 4
    assert len(four) == len(one)


@pytest.mark.parametrize(("kind", "mime", "name"), [
    ("IMAGE", "image/jpeg", "image.jpg"), ("IMAGE", "image/png", "image.png"),
    ("STICKER", "image/webp", "sticker.webp"), ("AUDIO", "audio/ogg", "audio.ogg"),
    ("AUDIO", "audio/mpeg", "audio.mp3"), ("VIDEO", "video/mp4", "video.mp4"),
    ("VIDEO", "video/3gpp", "video.3gp"), ("DOCUMENT", "application/pdf", "documento.pdf"),
])  # fmt: skip
def test_the_url_forces_attachment_the_real_type_no_cache_and_a_short_expiry(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage, kind: str, mime: str, name: str
) -> None:
    convo = inbox.convs["ana"]
    made = attach(migrator, inbox.a, convo, kind=kind, mime=mime)
    before = timezone.now()
    response = signed(inbox.ana).get(url_of(convo, made.pk))
    assert response.status_code == 200, response.content
    assert response["Cache-Control"] == "private, no-store"
    assert response["X-Content-Type-Options"] == "nosniff"
    body = response.json()
    assert set(body) == {"url", "expires_at"}
    query = parse_qs(urlsplit(body["url"]).query)
    assert urlsplit(body["url"]).path.endswith(str(made.attempt))  # el blob de su intento
    assert query["type"] == [mime] and query["expires"] == ["60"]
    assert query["cache"] == ["private, no-store"]
    assert query["disposition"][0].startswith(f'attachment; filename="{name}"')  # nunca inline
    expires = dt.datetime.fromisoformat(body["expires_at"])
    assert dt.timedelta(seconds=59) <= expires - before <= dt.timedelta(seconds=62)


@pytest.mark.parametrize(("kind", "mime", "inline"), [
    ("IMAGE", "image/jpeg", True), ("IMAGE", "image/png", True), ("STICKER", "image/webp", True),
    ("AUDIO", "audio/ogg", True), ("AUDIO", "audio/mp4", True), ("AUDIO", "audio/mpeg", True),
    ("AUDIO", "audio/aac", True), ("AUDIO", "audio/amr", False), ("VIDEO", "video/mp4", False),
    ("VIDEO", "video/3gpp", False),
])  # fmt: skip
def test_inline_is_only_for_images_and_playable_audio_and_changes_nothing_else(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage, kind: str, mime: str,
    inline: bool,
) -> None:  # fmt: skip
    """MEDIA-01/02: `?disposition=inline` pinta una imagen o reproduce un audio (AMR no: ningún
    navegador); otro tipo sigue `attachment` sin avisar."""
    convo = inbox.convs["ana"]
    made = attach(migrator, inbox.a, convo, kind=kind, mime=mime)
    asked: list[str] = []
    sign = blobs.presign_get  # la vista misma pide `attachment`, no solo el almacén lo fuerza

    def spy(key: str, **kw: Any) -> str:
        asked.append(kw["disposition"])
        return sign(key, **kw)

    blobs.presign_get = spy  # type: ignore[method-assign]
    response = signed(inbox.ana).get(url_of(convo, made.pk) + "?disposition=inline")
    assert response.status_code == 200, response.content
    assert response["Cache-Control"] == "private, no-store"
    assert response["X-Content-Type-Options"] == "nosniff"
    query = parse_qs(urlsplit(response.json()["url"]).query)
    assert query["type"] == [mime] and query["expires"] == ["60"]
    assert query["cache"] == ["private, no-store"]
    wanted = "inline" if inline else "attachment"
    assert query["disposition"][0].startswith(f'{wanted}; filename="{kind.lower()}.')
    assert asked == [wanted]
    plain = signed(inbox.ana).get(url_of(convo, made.pk) + "?disposition=attachment")
    assert parse_qs(urlsplit(plain.json()["url"]).query)["disposition"][0].startswith("attach")


def test_svg_gif_pdf_amr_and_3gp_are_never_served_inline_and_mp4_only_with_the_flag(
    settings: Any,
) -> None:
    assert media.INLINE == {
        "image/jpeg", "image/png", "image/webp",
        "audio/ogg", "audio/mp4", "audio/mpeg", "audio/aac",
    }  # fmt: skip
    assert media.INLINE | {media.VIDEO} <= storage.INLINE_TYPES  # el almacén también en línea
    assert settings.MEDIA_INLINE_VIDEO is False and not media.inline("video/mp4")  # por omisión
    settings.MEDIA_INLINE_VIDEO = "true"  # solo `True` (el valor de `env.boolean`) lo enciende
    assert not media.inline("video/mp4")
    settings.MEDIA_INLINE_VIDEO = True
    assert media.inline("video/mp4") and not media.inline("video/3gpp")
    assert not media.inline(None) and not media.inline("audio/amr")
    # MEDIA-03: el almacén sí admite un PDF en línea (otros propósitos); el recibido, la vista nunca
    assert "application/pdf" in EXTENSIONS and "application/pdf" not in media.INLINE
    for mime in ("audio/amr", "video/3gpp"):  # en el mapa, pero siempre adjunto
        assert mime in EXTENSIONS and not media.inline(mime), mime
        header = storage.disposition_header("x", "inline", mime)
        assert header.startswith("attachment;"), mime  # tampoco el almacén lo deja pasar
    for mime in ("image/svg+xml", "text/html", "image/gif"):
        assert mime not in media.INLINE and mime not in EXTENSIONS, mime  # ni llega a la ruta
    header = storage.disposition_header("image.svg", "inline", "image/svg+xml")
    assert header.startswith("attachment;")  # y el almacén lo vuelve a forzar


@pytest.mark.parametrize("flag", [False, True])
def test_a_received_mp4_plays_inline_only_with_the_flag_and_3gp_is_always_a_download(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage, settings: Any, flag: bool
) -> None:
    """MEDIA-09: `MEDIA_INLINE_VIDEO` apagado (por omisión), un MP4 pedido `inline` sale
    `attachment` como un 3GP (C4: `<video>` sin `referrerpolicy`); encendido, solo el MP4. La lista
    dice lo mismo (`inline`). Quién recibe la URL no cambia (el mismo 404) y C8 cuenta cada URL
    emitida, nunca un 404."""
    settings.MEDIA_INLINE_VIDEO = flag
    convo, a = inbox.convs["ana"], inbox.a
    mp4 = attach(migrator, a, convo, kind="VIDEO")
    gp3 = attach(migrator, a, convo, kind="VIDEO", mime="video/3gpp")
    ana, vera = signed(inbox.ana), signed(inbox.vera)
    for made, ext, inline in ((mp4, "mp4", flag), (gp3, "3gp", False)):
        url = ana.get(url_of(convo, made.pk) + "?disposition=inline").json()["url"]
        wanted = f'{"inline" if inline else "attachment"}; filename="video.{ext}"'
        assert parse_qs(urlsplit(url).query)["disposition"][0].startswith(wanted), ext
    shown = ana.get(f"{BASE}{convo}/messages/").json()["results"]
    rows = {r["id"]: r["attachment"] for r in shown}
    assert (rows[str(mp4.message)]["inline"], rows[str(gp3.message)]["inline"]) == (flag, False)
    hidden = {
        "de otra organización": url_of(inbox.convs["b"], attach(migrator, inbox.b,
                                       inbox.convs["b"], kind="VIDEO").pk),
        "de otra conversación": url_of(convo, attach(migrator, a, inbox.convs["sam"],
                                       kind="VIDEO").pk),
        "antivirus INFECTED": url_of(convo, attach(migrator, a, convo, kind="VIDEO",
                                     scan="INFECTED").pk),
        "antivirus PENDING": url_of(convo, attach(migrator, a, convo, kind="VIDEO",
                                    scan="PENDING").pk),
    }  # fmt: skip
    for case, url in hidden.items():
        assert reply(ana.get(url + "?disposition=inline")) == NOT_FOUND, case
    mine = attach(migrator, a, inbox.convs["vera"], kind="VIDEO")
    assert reply(vera.get(url_of(inbox.convs["vera"], mine.pk) + "?disposition=inline")) == (
        NOT_FOUND
    )  # sin ver al cliente (`contacts.view`): ni su video
    counted = "SELECT kind, sum(issued)::int FROM media_views WHERE organization_id = %s GROUP BY 1"
    assert dict(migrator.execute(counted, [a]).fetchall()) == {"VIDEO": 2}


def test_an_unknown_disposition_is_400_before_looking_and_403_still_comes_first(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage
) -> None:
    convo = inbox.convs["ana"]
    ok, other = attach(migrator, inbox.a, convo), attach(migrator, inbox.b, inbox.convs["b"])
    ana = signed(inbox.ana)
    urls = (url_of(convo, ok.pk), url_of(convo, uuid4()), url_of(inbox.convs["b"], other.pk))
    first, *rest = [ana.get(url + "?disposition=evil").json() for url in urls]
    assert all(body == first for body in rest)  # el mismo 400: no dice si existe ni de quién es
    assert ana.get(url_of(convo, ok.pk) + "?disposition=evil").status_code == 400
    assert reply(signed(inbox.bea).get(url_of(convo, ok.pk) + "?disposition=evil")) == DENIED


def test_every_other_case_is_the_same_404_and_the_permission_comes_first(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage
) -> None:
    a, mine = inbox.a, inbox.convs["vera"]
    ana, vera = signed(inbox.ana), signed(inbox.vera)
    ok = attach(migrator, a, mine)
    assert reply(vera.get(url_of(mine, ok.pk))) == NOT_FOUND  # sin ver al cliente: ni el medio
    give(a, inbox.m["vera"], SEES)
    assert vera.get(url_of(mine, ok.pk)).status_code == 200  # el caso bueno, para comparar
    other_org = attach(migrator, inbox.b, inbox.convs["b"])
    elsewhere = attach(migrator, a, inbox.convs["sam"])  # de sam: fuera del `OWN` de vera
    cases = {
        "desconocido": url_of(mine, uuid4()),
        "conversación desconocida": url_of(uuid4(), ok.pk),
        "de otra organización": url_of(inbox.convs["b"], other_org.pk),
        "de B por una conversación de A": url_of(mine, other_org.pk),
        "fuera del alcance": url_of(inbox.convs["sam"], elsewhere.pk),
        "de otra conversación": url_of(mine, elsewhere.pk),
    }
    for status in ("PENDING", "DOWNLOADING", "FAILED", "EXPIRED"):
        cases[status] = url_of(mine, attach(migrator, a, mine, status).pk)
    cases["antivirus PENDING"] = url_of(mine, attach(migrator, a, mine, scan="PENDING").pk)
    cases["antivirus INFECTED"] = url_of(mine, attach(migrator, a, mine, scan="INFECTED").pk)
    cases["antivirus ERROR"] = url_of(mine, attach(migrator, a, mine, scan="ERROR").pk)  # F7-15
    cases["otro propósito"] = url_of(mine, attach(migrator, a, mine, purpose="quote-pdf").pk)
    cases["tipo fuera del mapa"] = url_of(mine, attach(migrator, a, mine, mime="text/html").pk)
    for case, made in not_inbound(migrator, inbox, mine).items():
        cases[case] = url_of(mine, made.pk)
    cases["SVG"] = url_of(mine, attach(migrator, a, mine, mime="image/svg+xml").pk)
    for scan in ("PENDING", "INFECTED", "ERROR"):  # MEDIA-02: un audio sin CLEAN, igual
        made = attach(migrator, a, mine, kind="AUDIO", scan=scan)
        cases[f"audio antivirus {scan}"] = url_of(mine, made.pk)
    for scan in ("PENDING", "INFECTED", "ERROR"):  # MEDIA-03: un PDF sin CLEAN, igual
        made = attach(migrator, a, mine, kind="DOCUMENT", scan=scan, message_type="DOCUMENT")
        cases[f"PDF antivirus {scan}"] = url_of(mine, made.pk)
    for code in ("ENCRYPTED", "TYPE_NOT_ALLOWED", "TOO_LARGE"):
        made = attach(migrator, a, mine, "FAILED", "DOCUMENT", failure=code)
        cases[f"PDF {code}"] = url_of(mine, made.pk)
    audio = attach(migrator, a, inbox.convs["sam"], kind="AUDIO")
    cases["audio de otra conversación"] = url_of(mine, audio.pk)
    amr = attach(migrator, a, inbox.convs["sam"], kind="AUDIO", mime="audio/amr")
    cases["AMR fuera del alcance"] = url_of(inbox.convs["sam"], amr.pk)
    for case, url in cases.items():
        assert reply(vera.get(url)) == NOT_FOUND, case
        assert reply(vera.get(url + "?disposition=inline")) == NOT_FOUND, case  # MEDIA-01
        if case not in ("fuera del alcance", "de otra conversación", "AMR fuera del alcance"):
            assert reply(ana.get(url)) == NOT_FOUND, case  # ni con todo el alcance
    assert reply(signed(inbox.bea).get(url_of(mine, ok.pk))) == DENIED  # sin el permiso: 403
    assert reply(signed(inbox.bea).get(url_of(mine, uuid4()))) == DENIED  # sin mirar nada
    assert reply(Client().get(url_of(mine, ok.pk))) == UNAUTHENTICATED
    assert reply(signed(inbox.luis).get(url_of(mine, ok.pk))) == NOT_FOUND  # de B, no de A


def test_the_signed_url_and_its_signature_never_reach_the_logs(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage, caplog: pytest.LogCaptureFixture
) -> None:
    convo = inbox.convs["ana"]
    made = attach(migrator, inbox.a, convo)
    with caplog.at_level(logging.DEBUG):
        url = signed(inbox.ana).get(url_of(convo, made.pk)).json()["url"]
        shown = signed(inbox.ana).get(url_of(convo, made.pk) + "?disposition=inline").json()
    text = log_text(caplog)
    assert "http.request.completed" in text  # el registro de la petición sí está
    for leaked in (url, shown["url"], "memory://", "filename", str(made.attempt), "org/"):
        assert leaked not in text, leaked


@pytest.mark.parametrize("disposition", ["attachment", "inline"])
def test_a_real_s3_signature_carries_only_the_forced_headers_and_the_expiry(
    disposition: str,
) -> None:
    secret = "s3cr3t-never-in-a-url-" + "0" * 18  # una clave de prueba, sin red
    client = boto3.client(
        "s3", endpoint_url="https://storage.example.com", region_name="garage",
        aws_access_key_id="GKEXAMPLE", aws_secret_access_key=secret,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )  # fmt: skip
    key = storage.tenant_key(uuid4(), "message-media", uuid4())
    url = S3CompatibleStorage(bucket="crm", client=client).presign_get(
        key,
        expires_in=60,
        filename="image.jpg",
        content_type="image/jpeg",
        disposition=disposition,
    )
    query = parse_qs(urlsplit(url).query)
    assert secret not in url and query["X-Amz-Expires"] == ["60"]
    assert query["response-content-type"] == ["image/jpeg"]
    assert query["response-cache-control"] == ["private, no-store"]
    assert query["response-content-disposition"][0].startswith(f'{disposition}; filename="image')
    assert set(query) == {
        "X-Amz-Algorithm", "X-Amz-Credential", "X-Amz-Date", "X-Amz-Expires",
        "X-Amz-SignedHeaders", "X-Amz-Signature", "response-content-type",
        "response-content-disposition", "response-cache-control",
    }  # fmt: skip


# ---- MEDIA-03: el PDF que manda el cliente ----


def test_a_received_pdf_is_always_an_attachment_named_documento_pdf(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage
) -> None:
    convo = inbox.convs["ana"]
    made = attach(migrator, inbox.a, convo, kind="DOCUMENT", message_type="DOCUMENT")
    for asked in ("", "?disposition=inline", "?disposition=attachment"):
        response = signed(inbox.ana).get(url_of(convo, made.pk) + asked)
        assert response.status_code == 200, asked
        query = parse_qs(urlsplit(response.json()["url"]).query)
        assert query["type"] == ["application/pdf"] and query["expires"] == ["60"], asked
        assert query["disposition"] == [
            "attachment; filename=\"documento.pdf\"; filename*=UTF-8''documento.pdf"
        ], asked  # nunca `inline` ni el nombre del archivo guardado (`evil.html`)
        assert "evil" not in response.content.decode(), asked


def test_the_list_says_why_a_file_failed_only_for_reasons_of_the_file(
    inbox: SimpleNamespace, migrator: DB
) -> None:
    convo = inbox.convs["ana"]
    made = {
        code: attach(migrator, inbox.a, convo, "FAILED", "DOCUMENT", failure=code)
        for code in ("ENCRYPTED", "TYPE_NOT_ALLOWED", "TYPE_MISMATCH", "TOO_LARGE",
                     "TOKEN_INVALID", "CHANNEL_UNAVAILABLE", "UNAVAILABLE")
    }  # fmt: skip
    shown = signed(inbox.ana).get(f"{BASE}{convo}/messages/").json()["results"]
    rows = {r["id"]: r["attachment"] for r in shown}
    for code, row in made.items():
        wanted = code if code in ("ENCRYPTED", "TYPE_NOT_ALLOWED", "TYPE_MISMATCH",
                                  "TOO_LARGE") else None  # fmt: skip
        found = rows[str(row.message)]
        assert (found["kind"], found["status"], found["available"]) == ("DOCUMENT", "FAILED", False)
        assert found["failure_code"] == wanted, code


def test_without_seeing_the_contact_the_failure_reason_is_hidden_like_available(
    inbox: SimpleNamespace, migrator: DB
) -> None:
    convo = inbox.convs["vera"]  # su conversación, sin `contacts.view` sobre el cliente
    made = attach(migrator, inbox.a, convo, "FAILED", "DOCUMENT", failure="ENCRYPTED")

    def reason() -> Any:
        rows = signed(inbox.vera).get(f"{BASE}{convo}/messages/").json()["results"]
        (row,) = [r["attachment"] for r in rows if r["id"] == str(made.message)]
        return row["status"], row["failure_code"]

    assert reason() == ("FAILED", None)
    give(inbox.a, inbox.m["vera"], SEES)
    assert reason() == ("FAILED", "ENCRYPTED")
