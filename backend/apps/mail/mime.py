"""Analizador MIME puro (F12-02, ADR-052 §5 y §7): un mensaje RFC 5322 crudo, siempre hostil, a una
estructura normalizada con topes. Solo la biblioteca estándar: no toca la base, la red, Django ni
los logs. Nunca lanza: lo que no se entiende se omite y marca `malformed`; lo que pasa de un tope se
corta y marca `truncated`. El HTML sale **sin sanear** (eso es F12-05) y nunca se interpreta."""

import codecs
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.header import decode_header
from email.message import Message
from email.parser import BytesParser
from email.policy import Compat32
from email.utils import getaddresses, parsedate_to_datetime
from itertools import islice
from typing import Any, cast, override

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
HEADERS_MAX = 1000  # cabeceras que se guardan por parte
# Antes de llamar al parser, lo que pase de estos topes no se lee (y se marca): así ni una bomba de
# partes, de anidación, de líneas o de cabeceras crea millones de objetos ni agota la pila. Una
# línea termina en CRLF, CR o LF, como para el parser.
LINES_MAX = 2**20
HEADER_BLOCK_MAX = 2**20  # las cabeceras del mensaje, hasta la primera línea en blanco
_BOUNDARY_LINES = 10 * PARTS_MAX
_BOUNDARY_PARAMS = 2 * DEPTH_MAX
_LIMITS = ((rb"\r\n|\r|\n", LINES_MAX), (rb"(?:^|[\r\n])--", _BOUNDARY_LINES),
           (rb"(?i)boundary", _BOUNDARY_PARAMS))  # fmt: skip
AUTHSERV_ID = "mx.google.com"  # Gmail antepone el suyo; los de debajo los puede escribir cualquiera

_BAD_CODECS = {"idna", "punycode", "unicode-escape", "raw-unicode-escape"}
_INVISIBLE = set("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200b\u2060\ufeff")
_RESERVED = {"con", "prn", "aux", "nul"} | {f"{p}{n}" for p in ("com", "lpt") for n in range(10)}
_EMAIL = re.compile(r"[^\s@\ufffd]+@[^\s@\ufffd]+")
_MSG_ID = re.compile(r"<[^<>\s]{1,998}>")
_NO_REPLY = {"mailer-daemon", "no-reply", "noreply", "do-not-reply", "donotreply"}
_AUTH = ("spf", "dkim", "dmarc")
_FAILS = {"fail", "softfail", "hardfail", "permerror"}


@dataclass(frozen=True)
class Address:
    email: str  # en minúsculas
    name: str = ""


@dataclass(frozen=True)
class Attachment:  # solo metadatos: nada aquí dice si es seguro (lo decide F12-06, #1307)
    filename: str
    content_type: str
    size: int
    content_id: str
    inline: bool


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
        text = "".join(
            c if isinstance(c, str) else _to_text(c, cs) if cs else c.decode("raw-unicode-escape")
            for c, cs in chunks
        )
    except Exception:  # noqa: BLE001 — cabecera hostil, se queda en su forma visible
        text = str(value)[:HEADER_IN_MAX]
    return _line(text, cap)


def _addresses(msg: Message, name: str, out: ParsedMessage) -> tuple[Address, ...]:
    values = [str(v)[:HEADER_IN_MAX] for v in msg.get_all(name, [])[:ADDRESSES_MAX]]
    seen: dict[str, Address] = {}
    for raw_name, addr in getaddresses(values):
        email = _line(addr, HEADER_MAX).lower()  # sin U+FFFD: dos direcciones ilegibles chocarían
        if len(email) > 320 or email in seen or not _EMAIL.fullmatch(email):
            continue
        if len(seen) == ADDRESSES_MAX:
            out.truncated = True
            break
        seen[email] = Address(email, _decoded(raw_name, NAME_MAX))
    return tuple(seen.values())


def _auth(msg: Message) -> dict[str, str]:
    """El Authentication-Results más alto de `AUTHSERV_ID` (Gmail lo antepone; otro más abajo lo
    pudo escribir el remitente), sin RFC 2047, comillas ni comentarios; un método solo al principio
    de su cláusula. SPF y DMARC: el primero; DKIM: basta una firma válida. Ante la duda, `none`."""
    found = dict.fromkeys(_AUTH, "none")
    for raw in msg.get_all("Authentication-Results", [])[:PARTS_MAX]:
        value = str(raw)[:HEADER_MAX].lower()
        for _ in range(32):  # comillas y comentarios (anidados), hasta que no quede ninguno
            value, done = re.sub(r'"(?:[^"\\]|\\.)*"|\([^()"]*\)', " ", value), value
            if value == done:
                break
        if re.fullmatch(rf"\s*{re.escape(AUTHSERV_ID)}(\s+\d+)?\s*", value.split(";", 1)[0]):
            break
    else:
        return found
    if any(c in value for c in '"()\\'):  # comillas o paréntesis sin cerrar: no se adivina
        return found
    seen: set[str] = set()
    for clause in value.split(";")[1:]:
        if not (hit := re.match(r"\s*(spf|dkim|dmarc)\s*=\s*([a-z]+)", clause)):
            continue
        method, result = hit.groups()
        verdict = "pass" if result == "pass" else "fail" if result in _FAILS else "none"
        if method == "dkim" and found["dkim"] != "pass" and verdict != "none":
            found["dkim"] = verdict
        elif method != "dkim" and method not in seen:
            found[method] = verdict
            seen.add(method)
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
        out.attachments.append(Attachment(name, ctype, len(data), cid, inline))


def _parts(msg: Message, out: ParsedMessage) -> None:
    stack: list[tuple[Message, int]] = [(msg, 0)]
    count = 0
    while stack:
        part, depth = stack.pop()
        count += 1
        out.truncated |= getattr(part, "stored", 0) > HEADERS_MAX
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


class _Policy(Compat32):
    """compat32 con dos cambios: cada cabecera se guarda cortada a `HEADER_IN_MAX` (los parámetros
    los vuelve a leer el parser) y se lee con sus bytes de 8 bits como UTF-8 (RFC 6532)."""

    @override
    def header_source_parse(self, sourcelines: list[str]) -> tuple[str, str]:
        name, value = super().header_source_parse(sourcelines[:HEADERS_MAX])
        return name[:NAME_MAX], value[:HEADER_IN_MAX]

    @override
    def header_fetch_parse(self, name: str, value: str) -> str:
        return value.encode("ascii", "surrogateescape").decode("utf-8", "replace")


class _Capped(Message):
    stored = 0  # guarda como mucho `HEADERS_MAX` cabeceras; esto las cuenta todas

    @override
    def set_raw(self, name: str, value: Any) -> None:
        self.stored += 1
        if self.stored <= HEADERS_MAX:
            super().set_raw(name, value)


_POLICY = _Policy()


def _bounded(raw: bytes) -> bytes:
    """El prefijo de `raw` que se analiza, dentro de los topes de antes del parser."""
    view = memoryview(raw)[:RAW_MAX]
    blank = re.search(rb"(?:\r\n|\r|\n){2}", view[: HEADER_BLOCK_MAX + 4])
    view = view if blank or len(view) <= HEADER_BLOCK_MAX else view[:HEADER_BLOCK_MAX]
    for pattern, limit in _LIMITS:
        extra = next(islice(re.finditer(pattern, view), limit, None), None)
        view = view[: extra.start()] if extra else view
    return bytes(view)


def parse(raw: bytes) -> ParsedMessage:
    """El mensaje normalizado; nunca lanza ante una entrada hostil."""
    out = ParsedMessage()
    cut = _bounded(raw)
    out.truncated = len(cut) < len(raw)
    try:
        msg = BytesParser(_Capped, policy=_POLICY).parsebytes(cut)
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
