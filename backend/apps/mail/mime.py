"""Analizador MIME puro (F12-02, ADR-052 §5 y §7): un mensaje RFC 5322 crudo, siempre hostil, a una
estructura normalizada con topes. Solo la biblioteca estándar: no toca la base, la red, Django ni
los logs. Nunca lanza: lo que no se entiende se omite y marca `malformed`; lo que pasa de un tope se
corta y marca `truncated`. El HTML sale **sin sanear** (eso es F12-05) y nunca se interpreta."""

import codecs
import re
import struct
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import policy
from email.header import decode_header
from email.message import Message
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from enum import StrEnum
from itertools import islice
from typing import Any, cast

RAW_MAX = 50 * 1024 * 1024  # el mayor mensaje que Gmail recibe
DEPTH_MAX = 10
PARTS_MAX = 100
HTML_MAX = 512 * 1024
TEXT_MAX = 128 * 1024
HEADER_MAX = 8 * 1024  # una cabecera ya decodificada
HEADER_IN_MAX = 64 * 1024  # lo que se lee de una cabecera antes de decodificar
ADDRESSES_MAX = 100
REFERENCES_MAX = 100
NAME_MAX = 255
HEAD_BYTES = 64 * 1024  # lo que mira `classify_attachment`
# Antes de llamar al parser: más líneas de frontera o parámetros `boundary` que estos y el resto no
# se lee. Así una bomba de partes o de anidación no crea millones de objetos ni agota la pila.
_BOUNDARY_LINES = 10 * PARTS_MAX
_BOUNDARY_PARAMS = 5 * DEPTH_MAX
AUTHSERV_ID = "mx.google.com"  # Gmail antepone el suyo; los de debajo los puede escribir cualquiera

_BAD_CODECS = {"idna", "punycode", "unicode-escape", "raw-unicode-escape"}
_INVISIBLE = set("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200b\u2060\ufeff")
_RESERVED = {"con", "prn", "aux", "nul"} | {f"{p}{n}" for p in ("com", "lpt") for n in range(10)}
_MSG_ID = re.compile(r"<[^<>\s]{1,998}>")
_NO_REPLY = {"mailer-daemon", "no-reply", "noreply", "do-not-reply", "donotreply"}
_AUTH = ("spf", "dkim", "dmarc")
_FAILS = {"fail", "softfail", "hardfail", "permerror"}


class Scan(StrEnum):
    ALLOWED = "ALLOWED"
    BLOCKED = "BLOCKED"
    UNSCANNABLE = "UNSCANNABLE"


@dataclass(frozen=True)
class Verdict:
    status: Scan
    reason: str = ""  # código corto: "executable", "macro", "archive_member"…


@dataclass(frozen=True)
class Address:
    email: str  # en minúsculas
    name: str = ""


@dataclass(frozen=True)
class Attachment:
    filename: str
    content_type: str
    size: int
    content_id: str
    inline: bool
    verdict: Verdict


@dataclass
class ParsedMessage:
    subject: str = ""
    date: datetime | None = None
    message_id: str = ""
    in_reply_to: str = ""
    references: tuple[str, ...] = ()
    sender: Address | None = None
    to: tuple[Address, ...] = ()
    cc: tuple[Address, ...] = ()
    reply_to: tuple[Address, ...] = ()
    auth: dict[str, str] = field(default_factory=lambda: dict.fromkeys(_AUTH, "none"))
    text: str = ""
    html: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    auto_generated: bool = False
    truncated: bool = False
    malformed: bool = False


def _scrub(text: str) -> str:  # sin NUL ni sustitutos sueltos: PostgreSQL y UTF-8 no los guardan
    return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _to_text(data: bytes, charset: str | None) -> str:
    """Con reemplazo; un juego desconocido, no textual (rot13, zlib…) o vetado se lee como UTF-8."""
    try:
        codec = codecs.lookup((charset or "utf-8").strip()[:40]).name
        return data.decode("utf-8" if codec in _BAD_CODECS else codec, "replace")
    except LookupError, TypeError, ValueError:
        return data.decode("utf-8", "replace")


def _line(text: str, cap: int = HEADER_MAX) -> str:
    """Una línea visible: sin saltos (adiós a la inyección CRLF), controles ni reordenadores."""
    out = (" " if c in "\t\r\n" else c for c in text if c not in _INVISIBLE)
    return _scrub("".join(c for c in out if unicodedata.category(c) != "Cc")).strip()[:cap]


def _decoded(value: Any, cap: int = HEADER_MAX) -> str:
    """Una cabecera con RFC 2047 decodificado; los bytes sin juego conocido, con reemplazo."""
    if value is None:
        return ""
    if isinstance(value, str):  # desplegar antes: el espacio de un pliegue cuenta
        value = re.sub(r"\r?\n(?=[ \t])", "", value[:HEADER_IN_MAX])
    try:
        chunks = decode_header(value)
        text = "".join(c if isinstance(c, str) else _to_text(c, cs) for c, cs in chunks)
    except Exception:  # noqa: BLE001 — cabecera hostil, se queda en su forma visible
        text = str(value)[:HEADER_IN_MAX]
    return _line(text, cap)


def _addresses(msg: Message, name: str, out: ParsedMessage) -> tuple[Address, ...]:
    values = [str(v)[:HEADER_IN_MAX] for v in msg.get_all(name, [])[:ADDRESSES_MAX]]
    seen: dict[str, Address] = {}
    for raw_name, addr in getaddresses(values):
        email = _line(addr, HEADER_MAX).lower()
        if "@" not in email or " " in email or len(email) > 320 or email in seen:
            continue
        if len(seen) == ADDRESSES_MAX:
            out.truncated = True
            break
        seen[email] = Address(email, _decoded(raw_name, NAME_MAX))
    return tuple(seen.values())


def _auth(msg: Message) -> dict[str, str]:
    """El resumen del Authentication-Results de Gmail: el más alto de `AUTHSERV_ID` (Gmail lo
    antepone; uno más abajo con el mismo id lo pudo escribir el remitente). Sin él, todo `none`."""
    found = dict.fromkeys(_AUTH, "none")
    for raw in msg.get_all("Authentication-Results", [])[:PARTS_MAX]:
        value = re.sub(r"\([^()]*\)", " ", _decoded(raw).lower())
        if value.split(";", 1)[0].strip() == AUTHSERV_ID:
            break
    else:
        return found
    for method, result in re.findall(r"(?:^|[;\s])(spf|dkim|dmarc)\s*=\s*([a-z]+)", value):
        verdict = "pass" if result == "pass" else "fail" if result in _FAILS else "none"
        if found[method] != "pass" and verdict != "none":  # una firma DKIM válida basta
            found[method] = verdict
    return found


def is_auto_generated(headers: Mapping[str, Any] | Message) -> bool:
    """Correo de máquina (RFC 3834, listas, rebotes): no merece respuesta automática ni contacto."""
    plain = {str(k).lower(): v for k, v in headers.items()}
    pick = headers.get if isinstance(headers, Message) else plain.get  # la primera, si se repite

    def get(name: str) -> str:
        return _decoded(pick(name)).lower()

    return (
        get("auto-submitted").split(";", 1)[0].strip() not in ("", "no")
        or get("precedence").strip() in ("bulk", "list", "junk")
        or bool(get("list-id") or get("list-unsubscribe"))
        or any(addr.split("@", 1)[0] in _NO_REPLY for _, addr in getaddresses([get("from")]))
    )


def safe_filename(name: str) -> str:
    """El nombre final, sin rutas, controles, reordenadores ni nombres reservados de Windows."""
    name = _decoded(name, 4 * NAME_MAX).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if unicodedata.category(c) != "Cf" and c not in '<>:"|?*')
    name = name.strip(" .")
    if not name:
        return "adjunto"
    stem, dot, ext = name.rpartition(".")
    if (stem if dot else ext).split(".")[0].lower() in _RESERVED:
        name = f"_{name}"
    if len(name) > NAME_MAX:
        ext = name.rsplit(".", 1)[-1][:16] if "." in name else ""
        name = f"{name[: NAME_MAX - len(ext) - 1]}.{ext}" if ext else name[:NAME_MAX]
    return name


_BLOCKED_EXT = {
    **dict.fromkeys(
        "exe com scr pif bat cmd msi msp msc dll cpl jar class js jse vbs vbe wsf wsh ps1 psm1 "
        "hta lnk reg sh app apk scf inf chm gadget application appref-ms url iqy".split(),
        "executable",
    ),
    **dict.fromkeys("iso img vhd vhdx dmg".split(), "disk_image"),
    **dict.fromkeys("docm dotm xlsm xltm xlam pptm potm ppsm ppam sldm".split(), "macro"),
    **dict.fromkeys("html htm xhtml shtml mht mhtml svg svgz xht".split(), "active_content"),
}
_BLOCKED_TYPES = re.compile(
    r"application/(x-ms(download|-installer|dos-program|-shortcut)|x-dosexec|x-executable|x-sh"
    r"|x-bat|javascript|ecmascript|hta|java-archive|x-iso9660-image|x-apple-diskimage"
    r"|xhtml\+xml|vnd\.ms-[a-z.]*macroenabled[a-z.0-9]*)|text/(html|javascript|x-sh)"
    r"|image/svg\+xml"
)
_MAGIC = {  # PE, ELF, Mach-O (y clases Java), scripts con shebang; VHD y VHDX
    **dict.fromkeys(
        (b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"#!"),
        "executable",
    ),
    **dict.fromkeys((b"conectix", b"vhdxfile"), "disk_image"),
}
_ACTIVE = (b"<!doctype html", b"<html", b"<head", b"<body", b"<script", b"<svg", b"<iframe")
_ARCHIVES = {"zip", "rar", "7z", "gz", "tgz", "tar", "bz2", "xz", "cab", "arj", "lz", "zst"}


def _extension(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in (name := safe_filename(name)) else ""


def _zip(head: bytes) -> Verdict | None:
    """Los nombres que dejan ver las cabeceras locales del zip dentro de `head`, sin descomprimir:
    se buscan una a una, así que sirve aunque los tamaños vayan en el descriptor de datos y ve
    también las de un zip guardado sin comprimir dentro de otro."""
    pending = cast(Verdict | None, None)
    for hit in islice(re.finditer(rb"PK\x03\x04", head), PARTS_MAX * 10):
        if len(head) < hit.start() + 30:
            break
        flags, size = struct.unpack_from("<H18xH", head, hit.start() + 6)
        member = head[hit.start() + 30 : hit.start() + 30 + size].decode("utf-8", "replace")
        if member.lower().endswith("vbaproject.bin"):
            return Verdict(Scan.BLOCKED, "macro")
        if (ext := _extension(member)) in _BLOCKED_EXT:
            return Verdict(Scan.BLOCKED, "archive_member")
        if flags & 1:
            pending = Verdict(Scan.UNSCANNABLE, "encrypted_archive")
        elif ext in _ARCHIVES:
            pending = pending or Verdict(Scan.UNSCANNABLE, "nested_archive")
    return pending


def classify_attachment(name: str, declared: str, head_bytes: bytes) -> Verdict:
    """`BLOCKED` si la extensión, el tipo declarado **o** los bytes mágicos lo delatan; solo mira
    `head_bytes` (los primeros `HEAD_BYTES`): el antivirus de F12-06 hace el resto."""
    head = head_bytes[:HEAD_BYTES]
    for magic, reason in _MAGIC.items():
        if head.startswith(magic):
            return Verdict(Scan.BLOCKED, reason)
    if head[32769:32774] == b"CD001":
        return Verdict(Scan.BLOCKED, "disk_image")
    start = head[:1024].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if start.startswith(_ACTIVE):
        return Verdict(Scan.BLOCKED, "active_content")
    if start.startswith(b"<?xml") and b"<svg" in start:
        return Verdict(Scan.BLOCKED, "active_content")
    if head.startswith(b"\xd0\xcf\x11\xe0") and b"V\x00B\x00A\x00" in head:
        return Verdict(Scan.BLOCKED, "macro")
    if why := _BLOCKED_EXT.get(_extension(name)):
        return Verdict(Scan.BLOCKED, why)
    if _BLOCKED_TYPES.fullmatch(declared.strip().lower()):
        return Verdict(Scan.BLOCKED, "content_type")
    return (_zip(head) if head.startswith(b"PK\x03\x04") else None) or Verdict(Scan.ALLOWED)


def _body(payload: bytes, charset: str | None, cap: int, out: ParsedMessage) -> str:
    data = _scrub(_to_text(payload[:cap], charset)).replace("\r\n", "\n").encode("utf-8")
    out.truncated |= len(payload) > cap or len(data) > cap  # latin-1 o cp1252 crecen en UTF-8
    return data[:cap].decode("utf-8", "ignore")


def _part(part: Message, out: ParsedMessage) -> None:
    ctype = part.get_content_type()[:NAME_MAX]
    disposition = part.get_content_disposition()
    filename = part.get_filename()
    data = payload if isinstance(payload := part.get_payload(decode=True), bytes) else b""
    body = ctype in ("text/plain", "text/html") and disposition != "attachment" and not filename
    if body and ctype == "text/plain" and not out.text:
        out.text = _body(data, part.get_content_charset(), TEXT_MAX, out)
    elif body and ctype == "text/html" and not out.html:
        out.html = _body(data, part.get_content_charset(), HTML_MAX, out)
    elif not body:
        cid = _decoded(part.get("Content-ID"), 998).strip("<> ")
        name = safe_filename(filename or "")
        inline = disposition == "inline" or (disposition is None and bool(cid))
        verdict = classify_attachment(name, ctype, data[:HEAD_BYTES])
        out.attachments.append(Attachment(name, ctype, len(data), cid, inline, verdict))


def _parts(msg: Message, out: ParsedMessage) -> None:
    stack: list[tuple[Message, int]] = [(msg, 0)]
    count = 0
    while stack:
        part, depth = stack.pop()
        count += 1
        if count > PARTS_MAX or depth > DEPTH_MAX:
            out.truncated = True
            if count > PARTS_MAX:
                return
            continue
        try:
            if part.is_multipart():
                children = cast(list[Message], part.get_payload())
                stack.extend((c, depth + 1) for c in reversed(children) if isinstance(c, Message))
            elif part.get_content_maintype() == "multipart":  # sin su frontera: no se adivina
                out.malformed = True
            else:
                _part(part, out)
        except Exception:  # noqa: BLE001 — una parte hostil no tumba las demás
            out.malformed = True


def _headers(msg: Message, out: ParsedMessage) -> None:
    out.subject = _decoded(msg.get("Subject"))
    ids = [
        _MSG_ID.findall(_decoded(msg.get(name))) + [""] for name in ("Message-ID", "In-Reply-To")
    ]
    out.message_id, out.in_reply_to = ids[0][0], ids[1][0]
    refs = _MSG_ID.findall(_decoded(msg.get("References"), HEADER_IN_MAX))
    out.truncated |= len(refs) > REFERENCES_MAX
    out.references = tuple(refs[-REFERENCES_MAX:])  # los últimos son los más cercanos
    out.sender = next(iter(_addresses(msg, "From", out)), None)
    out.to, out.cc = _addresses(msg, "To", out), _addresses(msg, "Cc", out)
    out.reply_to = _addresses(msg, "Reply-To", out)
    out.auth = _auth(msg)
    out.auto_generated = is_auto_generated(msg)
    try:
        date = parsedate_to_datetime(_decoded(msg.get("Date")))
        out.date = (date if date.tzinfo else date.replace(tzinfo=UTC)).astimezone(UTC)
    except TypeError, ValueError, IndexError, OverflowError:
        out.date = None


def parse(raw: bytes) -> ParsedMessage:
    """El mensaje normalizado; nunca lanza ante una entrada hostil."""
    out = ParsedMessage()
    cut = raw[:RAW_MAX]
    for pattern, limit in ((rb"(?m)^--", _BOUNDARY_LINES), (rb"(?i)boundary", _BOUNDARY_PARAMS)):
        extra = next(islice(re.finditer(pattern, cut), limit, None), None)
        cut = cut[: extra.start()] if extra else cut
    out.truncated = len(cut) < len(raw)
    try:
        msg = BytesParser(policy=policy.compat32).parsebytes(cut)
    except Exception:  # noqa: BLE001 — ni cabeceras se pudieron leer
        out.malformed = True
        return out
    out.malformed = bool(msg.defects)
    for step in (_headers, _parts):
        try:
            step(msg, out)
        except Exception:  # noqa: BLE001 — lo que falta queda vacío, y se dice
            out.malformed = True
    return out
