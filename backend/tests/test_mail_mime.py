"""F12-02 (#1301; ADR-052 §5 y §7, Proposed): el analizador MIME puro ante un corpus hostil. Cada
fixture de `apps/mail/tests/fixtures/` tiene su prueba; las bombas, las cabeceras gigantes y los zip
(EICAR incluido: el repositorio no guarda la cadena entera) se arman aquí. Sin base de datos."""

import ast
import io
import random
import struct
import time
import tracemalloc
import zipfile
from email.parser import BytesParser
from pathlib import Path

import pytest
from django.conf import settings

from apps.mail import mime
from apps.mail.mime import Scan, classify_attachment, is_auto_generated, parse, safe_filename
from tests.test_antivirus import EICAR

FIXTURES = Path(mime.__file__).parent / "tests" / "fixtures"
CORPUS = {
    "bad_boundaries.eml", "bounce.eml", "broken_encodings.eml",
    "headers_hostile.eml", "hostile_names.eml", "mixed_charsets.eml", "nested_html_script.eml",
}  # fmt: skip


def load(name: str) -> mime.ParsedMessage:
    return parse((FIXTURES / name).read_bytes())


def zipped(*members: tuple[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members:
            z.writestr(name, data)
    return buf.getvalue()


def encrypted(data: bytes) -> bytes:  # el bit 0 de la primera cabecera local: cifrada
    return data[:6] + struct.pack("<H", 1) + data[8:]


def multipart(*leaves: bytes) -> bytes:
    body = b"".join(b"--m\n" + leaf + b"\n" for leaf in leaves)
    return b"Content-Type: multipart/mixed; boundary=m\n\n" + body + b"--m--\n"


def nested(levels: int) -> bytes:
    head, tail = b"", b""
    for i in range(levels):
        head += b"Content-Type: multipart/mixed; boundary=b%d\n\n--b%d\n" % (i, i)
        tail = b"\n--b%d--\n" % i + tail
    return head + b"Content-Type: text/plain\n\nfondo" + tail


def within_caps(msg: mime.ParsedMessage) -> None:
    assert len(msg.text.encode()) <= mime.TEXT_MAX and len(msg.html.encode()) <= mime.HTML_MAX
    assert len(msg.attachments) < mime.PARTS_MAX and len(msg.subject) <= mime.HEADER_MAX
    assert max(len(msg.to), len(msg.cc), len(msg.reply_to)) <= mime.ADDRESSES_MAX
    assert len(msg.references) <= mime.REFERENCES_MAX
    for text in (msg.subject, msg.text, msg.html, *(a.filename for a in msg.attachments)):
        assert "\x00" not in text
        text.encode("utf-8")  # sin sustitutos sueltos


def test_mixed_charsets_decode_headers_and_parts() -> None:
    msg = load("mixed_charsets.eml")
    assert msg.subject == "Cotización ñandú urgente"
    assert msg.sender == mime.Address("jose.perez@example.com", "José Pérez")
    assert [a.email for a in msg.to] == ["ventas@example.com", "ana@example.com"]  # sin duplicados
    assert msg.cc == (mime.Address("nandu@example.com", "Ñandu"),)
    assert msg.text == "Precio del baño: 10 ¤"
    assert msg.html == "<p>Hola ¡</p>"  # juego desconocido: UTF-8 con reemplazo
    assert msg.date is not None and msg.date.isoformat() == "2026-12-01T15:00:00+00:00"
    assert (msg.message_id, msg.truncated, msg.malformed) == ("<mixed.1@example.com>", False, False)


def test_broken_base64_and_quoted_printable_decode_with_replacement() -> None:
    msg = load("broken_encodings.eml")
    assert msg.text == "Hola mundo"
    assert msg.html.startswith("<p>café \ufffd") and msg.html.endswith("fin</p>")


def test_malformed_boundaries_hide_nothing_and_keep_what_they_have() -> None:
    msg = load("bad_boundaries.eml")  # una frontera que no aparece y otra sin cerrar
    assert (msg.text, msg.malformed) == ("visible", True)
    assert [(a.filename, a.verdict.status) for a in msg.attachments] == [("a.pdf", Scan.ALLOWED)]


def test_nested_parts_keep_html_unsanitized_and_inline_metadata() -> None:
    msg = load("nested_html_script.eml")
    assert msg.text == "texto"
    assert "<script>alert(1)</script>" in msg.html  # sin sanear: eso es F12-05
    inline, svg = msg.attachments
    assert (inline.content_id, inline.inline, inline.size) == ("logo@example.com", True, 8)
    assert (svg.filename, svg.inline, svg.verdict.reason) == ("logo.png", False, "active_content")


def test_hostile_filenames_are_sanitized_and_classified() -> None:
    got = [(a.filename, a.verdict.reason) for a in load("hostile_names.eml").attachments]
    assert got == [
        ("passwd", ""), ("facturafdp.exe", "executable"), ("exe.pdf", ""),  # sin el RTL override
        ("factura.pdf.exe", "executable"), ("nota.html", "active_content"),  # ancho cero
    ]  # fmt: skip


def test_hostile_headers() -> None:
    msg = load("headers_hostile.eml")
    assert msg.subject == "hola  Bcc: x@evil.invalid"  # el primero, sin CR ni LF
    assert msg.sender == mime.Address("attacker@evil.invalid", "ceo@example.com")
    assert [a.email for a in msg.to] == ["a@example.com", "b@example.com"]
    assert msg.reply_to == (mime.Address("reply@example.com", "Soporte gnp.exe"),)
    assert msg.auth == {"spf": "pass", "dkim": "fail", "dmarc": "fail"}  # el de abajo es falso
    assert (msg.message_id, msg.in_reply_to) == ("<hostile.1@example.com>", "<prev.2@example.com>")
    assert msg.references == ("<a.1@example.com>", "<prev.2@example.com>", "<c.3@example.com>")
    assert msg.date is None


AR = "Authentication-Results: "


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (f"{AR}mx.google.com.evil.invalid; dkim=pass\n", {"dkim": "none"}),
        (f"{AR}relay.example.com; dkim=fail\n{AR}mx.google.com; dkim=pass\n", {"dkim": "pass"}),
        (f"{AR}mx.google.com; spf=softfail; dmarc=temperror\n", {"spf": "fail"}),
        (f"{AR}mx.google.com;dkim=pass;dkim=fail;spf=permerror\n", {"dkim": "pass", "spf": "fail"}),
    ],
)  # fmt: skip
def test_authentication_results_summary(headers: str, expected: dict[str, str]) -> None:
    got = parse(headers.encode() + b"\nx").auth
    assert got == {"spf": "none", "dkim": "none", "dmarc": "none", **expected}


def test_corpus_auto_generated_mail() -> None:
    bounce = load("bounce.eml")
    assert bounce.auto_generated and bounce.text == "No se pudo entregar."
    assert not load("mixed_charsets.eml").auto_generated
    assert parse(b"Precedence: bulk\nPrecedence: first-class\n\nx").auto_generated  # la primera


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Auto-Submitted": "auto-replied; owner-email=x@example.com"}, True),
        ({"auto-submitted": "No; x=y"}, False), ({"Precedence": "JUNK"}, True),
        ({"Precedence": "list"}, True), ({"Precedence": "first-class"}, False),
        ({"List-Unsubscribe": "<mailto:u@example.com>"}, True), ({"List-Id": "<l.x>"}, True),
        ({"From": "No-Reply <no-reply@example.com>"}, True), ({"From": "donotreply@x.y"}, True),
        ({"From": "noreply.team@example.com"}, False),
        ({"From": "Ana <ana@example.com>", "Subject": "Precedence: bulk"}, False),
    ],
)  # fmt: skip
def test_is_auto_generated(headers: dict[str, str], expected: bool) -> None:
    assert is_auto_generated(headers) is expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("", "adjunto"), ("...", "adjunto"), ("C:\\x\\evil.exe", "evil.exe"), ("aux", "_aux"),
        ("lpt1.log", "_lpt1.log"), ("COM10.txt", "COM10.txt"), ("a\x00b\r\n.txt", "ab  .txt"),
        ("doc.pdf. . ", "doc.pdf"), ("a\u200db.txt", "ab.txt"),
        ("x" * 300 + ".pdf", "x" * 251 + ".pdf"),
    ],
)  # fmt: skip
def test_safe_filename(name: str, expected: str) -> None:
    assert safe_filename(name) == expected


PE, PDF, OLE = b"MZ\x90\x00", b"%PDF-1.7\n", b"\xd0\xcf\x11\xe0"
BIN, Z = "application/octet-stream", "application/zip"
OK, NO, UN = Scan.ALLOWED, Scan.BLOCKED, Scan.UNSCANNABLE


@pytest.mark.parametrize(
    ("name", "declared", "head", "status", "why"),
    [
        ("a.pdf", "application/pdf", PDF, OK, ""),
        ("photo.jpg", "image/jpeg", b"\x89PNG\r\n\x1a\n", OK, ""),  # no coincide; inofensivo
        ("a.doc", BIN, OLE + b"\x00" * mime.HEAD_BYTES + b"V\x00B\x00A\x00", OK, ""),  # tras HEAD
        ("a.ISO", BIN, b"", NO, "disk_image"),
        ("a.xlsm", BIN, b"", NO, "macro"),
        ("a.bin", "application/x-msdownload", b"", NO, "content_type"),
        ("a.bin", "Text/HTML", b"", NO, "content_type"),
        ("a.bin", "application/vnd.ms-excel.sheet.macroEnabled.12", b"", NO, "content_type"),
        ("report.pdf", "application/pdf", PE, NO, "executable"),  # nombre y tipo de PDF
        ("a.pdf", "application/pdf", b"\x7fELF", NO, "executable"),
        ("a.pdf", "application/pdf", b"\xcf\xfa\xed\xfe", NO, "executable"),
        ("a.txt", "text/plain", b"#!/bin/sh\n", NO, "executable"),
        ("a.dat", BIN, b"\x00" * 32769 + b"CD001", NO, "disk_image"),
        ("a.dat", BIN, b"vhdxfile", NO, "disk_image"),
        ("a.txt", "text/plain", b"\n <!DOCTYPE html><p>", NO, "active_content"),
        ("a.xml", "text/xml", b'<?xml version="1.0"?><svg>', NO, "active_content"),
        ("a.doc", "application/msword", OLE + b"V\x00B\x00A\x00", NO, "macro"),
        ("a.doc", "application/msword", OLE + b"\x00" * 9, OK, ""),
        ("a.zip", Z, zipped(("a.txt", b"x")), OK, ""),
        ("a.docx", Z, zipped(("word/vbaProject.bin", b"")), NO, "macro"),
        ("a.zip", Z, encrypted(zipped(("a.txt", b"x"))), UN, "encrypted_archive"),
        ("a.zip", Z, zipped(("in.zip", zipped(("a.txt", b"x")))), UN, "nested_archive"),
        ("a.zip", Z, zipped(("in.zip", zipped(("a.exe", PE)))), NO, "archive_member"),  # se ve
        ("a.zip", Z, encrypted(zipped(("a.txt", b""), ("b.exe", b""))), NO, "archive_member"),
        ("a.zip", Z, zipped(("in.zip", b""), ("b.scr", b"")), NO, "archive_member"),
        *[("a.zip", Z, zipped((member, EICAR)), NO, "archive_member") for member in (
            "eicar.com", "x.exe.", "x.exe  ", "x\u202efdp.exe", "x.pdf.exe", "../x/y.lnk")],
    ],
)  # fmt: skip
def test_classify_attachment(name: str, declared: str, head: bytes, status: Scan, why: str) -> None:
    assert classify_attachment(name, declared, head) == mime.Verdict(status, why)


@pytest.mark.parametrize(
    "charset", ["punycode", "idna", "rot13", "unicode-escape", "zlib", "x" * 99]
)
def test_hostile_charsets_fall_back_to_utf8_with_replacement(charset: str) -> None:
    raw = b"Content-Type: text/plain; charset=" + charset.encode() + b"\n\nxn--\\u0041 \xff"
    assert parse(raw).text == "xn--\\u0041 \ufffd"


def test_depth_and_parts_caps() -> None:
    assert (parse(nested(10)).text, parse(nested(10)).truncated) == ("fondo", False)
    assert (parse(nested(11)).text, parse(nested(11)).truncated) == ("", True)
    leaf = b"Content-Type: application/pdf\n\n%PDF"
    full, over = parse(multipart(*[leaf] * 99)), parse(multipart(*[leaf] * 100))  # con la raíz
    assert (len(full.attachments), full.truncated) == (99, False)
    assert (len(over.attachments), over.truncated) == (99, True)


@pytest.mark.parametrize(("ctype", "cap"), [("plain", mime.TEXT_MAX), ("html", mime.HTML_MAX)])
def test_body_caps_in_utf8_bytes(ctype: str, cap: int) -> None:
    head = b"Content-Type: text/" + ctype.encode() + b"; charset=latin-1\n\n"
    exact, over = parse(head + b"a" * cap), parse(head + b"\xf1" * cap)
    assert (len(exact.text or exact.html), exact.truncated) == (cap, False)
    assert len((over.text or over.html).encode()) == cap and over.truncated  # ñ ocupa 2 bytes


def test_giant_and_repeated_headers_are_capped() -> None:
    to = b", ".join(b"u%d@example.com" % i for i in range(3000))
    refs = b" ".join(b"<r%d@example.com>" % i for i in range(500))
    msg = parse(b"Subject: " + b"s" * 2**20 + b"\nTo: " + to + b"\nReferences: " + refs + b"\n\nx")
    assert len(parse(b"Cc: a@example.com\n" * 50_000 + b"\nx").cc) == 1  # solo las 100 primeras
    assert len(msg.subject) == mime.HEADER_MAX and len(msg.to) == mime.ADDRESSES_MAX
    assert msg.references[0] == "<r400@example.com>" and len(msg.references) == 100
    assert msg.truncated


def test_raw_over_the_cap_is_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mime, "RAW_MAX", 64)
    msg = parse(b"Subject: corto\n\n" + b"y" * 200)
    assert msg.subject == "corto" and msg.text == "y" * 48 and msg.truncated


def test_part_and_nesting_bombs_stay_bounded_in_time_and_memory() -> None:
    bombs = (multipart(*[b"\nx"] * 200_000), nested(2000), b"boundary=" * 10**6)
    tracemalloc.start()
    started = time.monotonic()
    try:
        for bomb in bombs:
            msg = parse(bomb)
            assert msg.truncated
            within_caps(msg)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert time.monotonic() - started < 10 and peak < 64 * 2**20


def test_parse_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:  # un paso que falla no se lleva los demás
        patch.setattr(mime, "_auth", lambda msg: 1 / 0)
        assert (parse(b"Subject: x\n\ny").text, parse(b"x").malformed) == ("y", True)
    monkeypatch.setattr(BytesParser, "parsebytes", lambda *a, **k: 1 / 0)
    assert parse(b"Subject: x\n\ny") == mime.ParsedMessage(malformed=True)


TOKENS = (
    b"\n--m\n", b"\n--b--\n", b"=?utf-8?b?", b"?=", b"=?x-zz?q?=FF?=", b"boundary=", b"\r\n\r\n",
    b"\x00", b"\xff\xfe", "\u202e".encode(), b"Content-Type: multipart/mixed; boundary=m\n",
    b"Content-Transfer-Encoding: base64\n", b"filename*=utf-8''%E2%80%AE", b"charset=punycode",
)  # fmt: skip


def test_fuzzed_corpus_never_raises_and_respects_caps() -> None:
    rng = random.Random(1301)  # noqa: S311 — casos de prueba, no secretos
    assert {p.name for p in FIXTURES.iterdir()} == CORPUS  # y cada una tiene su prueba arriba
    seeds = [(FIXTURES / name).read_bytes() for name in sorted(CORPUS)]
    started = time.monotonic()
    for _ in range(1500):  # insertar, cambiar o borrar trozos: fichas MIME, bytes al azar o nada
        raw = bytearray(rng.choice(seeds))
        for _ in range(rng.randint(1, 8)):
            at, size = rng.randrange(len(raw) + 1), rng.randint(1, 50)
            new = rng.choice((rng.choice(TOKENS) * size, rng.randbytes(size), b""))
            raw[at : at + rng.choice((0, 1, size))] = new
        within_caps(parse(bytes(raw)))
    assert time.monotonic() - started < 60


def test_the_package_is_pure_stdlib_without_models_routes_or_settings() -> None:
    allowed = {
        "codecs", "collections", "dataclasses", "datetime", "email", "enum", "itertools", "re",
        "struct", "typing", "unicodedata",
    }  # fmt: skip
    tree = ast.parse(Path(mime.__file__).read_text())
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert {str(name).split(".")[0] for name in imported} <= allowed
    files = {p.name for p in Path(mime.__file__).parent.iterdir()} - {"__pycache__"}
    assert files == {"__init__.py", "mime.py", "tests"}  # sin models, migraciones, urls ni apps
    assert not any(app.startswith("apps.mail") for app in settings.INSTALLED_APPS)
