"""Una Graph API falsa de Meta (WhatsApp Business): sin red y con los errores de ADR-029 §8, más
lo que el alta de coexistencia necesita (ADR-032 §2, F7-13c): el intercambio del código, la
suscripción al WABA, las dos sincronizaciones de una sola vez y `is_on_biz_app`.

`FakeGraph.handle(método, ruta, cabeceras, cuerpo)` devuelve `(estado, cabeceras, cuerpo)` o lanza
`Cut` o `Timeout`. Los códigos de error son los conocidos de Meta a la fecha del diseño: se
reconfirman con su documentación al implementar el adaptador (F7-05) y este módulo cambia con ellos.
"""

import json
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

from tests.meta_sim import GRAPH_VERSION
from tests.meta_sim.social import APP_ID
from tests.meta_sim.webhooks import (
    DISPLAY_NUMBER,
    MEDIA_HOST,
    PHONE_NUMBER_ID,
    TEST_APP_SECRET,
    WABA_ID,
)

TEST_TOKEN = "meta-sim-test-access-token-not-real"  # noqa: S105 — dato ficticio de test
# nombre -> (estado HTTP, código de Meta, subcódigo, título)
ERRORS: dict[str, tuple[int, int, int | None, str]] = {
    "token": (401, 190, None, "Invalid OAuth access token"),
    "rate_limit": (400, 130429, None, "Rate limit hit"),
    "pair_rate_limit": (400, 131056, None, "Pair rate limit hit"),
    "no_number": (400, 100, 33, "Unsupported post request. Object does not exist"),
    "window_closed": (400, 131047, None, "Re-engagement message"),
    "unreachable": (400, 131026, None, "Message undeliverable"),
    "quality": (400, 131048, None, "Spam rate limit hit"),
    "template": (404, 132001, None, "Template name does not exist in the translation"),
    "server": (500, 1, None, "An unknown error occurred"),
}
# Los del alta (F7-13c). Las páginas de Meta leídas el 2026-12-05 [S1] [S4] no documentan ninguno:
# los del código (36007, 36009) son los de Facebook Login; los de `smb_app_data`, SIN CONFIRMAR.
SIGNUP_ERRORS: dict[str, tuple[int, int, int | None, str]] = {
    "code_expired": (400, 100, 36007, "This authorization code has expired."),
    "code_used": (400, 100, 36009, "This authorization code has been used."),
    "code_invalid": (400, 100, None, "Invalid verification code format."),
    "client": (400, 1, None, "Error validating client secret."),
    "sync_repeated": (400, 100, None, "Sync already requested for this phone number"),
    "sync_expired": (400, 100, None, "Sync window expired for this phone number"),
    "not_on_biz_app": (400, 100, None, "Phone number is not on the WhatsApp Business app"),
}
CODES = {"sim-code-valid": "valid", "sim-code-expired": "expired"}  # código -> estado
SYNC_TYPES = ("smb_app_state_sync", "history")


# MEDIA-03: un PDF limpio y otro con el archivo de prueba EICAR (armado en dos trozos: el
# repositorio no guarda la cadena entera) en un objeto `stream`, que clamd extrae y reconoce.
PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
EICAR_PDF = (
    b"%PDF-1.4\n1 0 obj\n<< /Length 68 >>\nstream\n" + EICAR + b"\nendstream\nendobj\n%%EOF\n"
)


@dataclass
class FakeMedia:
    """Un medio de Meta: la consulta del id (`lookup`) y la descarga (`blob`) con su estado, el host
    de la URL que se devuelve, las cabeceras de la descarga y el tipo que Meta declara (`mime`, que
    el CRM nunca cree)."""

    content: bytes
    lookup: int = 200
    blob: int = 200
    host: str = MEDIA_HOST
    headers: dict[str, str] = field(default_factory=dict)
    mime: str = "image/jpeg"


class Cut(Exception):  # noqa: N818 — la conexión se cortó antes de la respuesta
    pass


class Timeout(Exception):  # noqa: N818 — la respuesta no llegó a tiempo
    pass


Response = tuple[int, dict[str, str], bytes]
LOST = {
    "cut_after": Cut,
    "timeout_after": Timeout,
}  # Meta ya lo aceptó, pero la respuesta se pierde
KINDS = {"text": "body", "image": "id", "document": "id"}  # el campo que cada tipo exige
OUTCOMES = ("ok", "slow", "cut", "timeout", *LOST, *ERRORS)


@dataclass
class FakeGraph:
    """Estado y comportamiento de la API falsa. `script` fija el resultado de las próximas
    llamadas guionizables (envío, subida de medios, intercambio del código, `subscribed_apps` y
    `smb_app_data`), una por llamada; sin script, salen bien."""

    token: str = TEST_TOKEN
    numbers: dict[str, str] = field(default_factory=lambda: {PHONE_NUMBER_ID: WABA_ID})
    slow_seconds: float = 0.05
    script: deque[str] = field(default_factory=deque)
    sent: list[dict[str, Any]] = field(default_factory=list)  # lo que "se envió" a clientes
    requests: list[tuple[str, str]] = field(default_factory=list)  # (método, ruta) recibidos
    calls: list[dict[str, Any]] = field(default_factory=list)  # método, ruta, query y cabeceras
    quality: str = "GREEN"
    tier: str = "TIER_1K"
    media: dict[str, FakeMedia] = field(default_factory=dict)
    uploads: list[bytes] = field(default_factory=list)  # los cuerpos de las subidas de medios
    # El alta de coexistencia: códigos de Embedded Signup (`valid`, `expired`, `used`), los WABA
    # suscritos, los números en la app del teléfono, las sincronizaciones pedidas y si sigue abierto
    # el plazo de 24 h desde el alta.
    codes: dict[str, str] = field(default_factory=lambda: dict(CODES))
    subscribed: list[str] = field(default_factory=list)
    on_biz_app: set[str] = field(default_factory=set)
    syncs: list[tuple[str, str]] = field(default_factory=list)  # (número, `sync_type`)
    sync_open: bool = True
    app_secret: str = TEST_APP_SECRET  # el `client_secret` del intercambio del código

    def then(self, *outcomes: str) -> FakeGraph:
        unknown = set(outcomes) - set(OUTCOMES)
        if unknown:
            raise ValueError(f"resultado desconocido: {sorted(unknown)}")
        self.script.extend(outcomes)
        return self

    def handle(
        self, method: str, target: str, headers: dict[str, str], body: bytes | None
    ) -> Response:
        parts = urlsplit(target)
        path, query = parts.path.strip("/").split("/"), parse_qs(parts.query)
        self.requests.append((method, parts.path))
        self.calls.append(
            {"method": method, "path": parts.path, "query": query, "headers": dict(headers)}
        )
        if (method, path) == ("GET", [GRAPH_VERSION, "oauth", "access_token"]):
            return self._exchange(query)  # sin token: lo autentican el id y el secreto de la app
        if {k.lower(): v for k, v in headers.items()}.get(
            "authorization"
        ) != f"Bearer {self.token}":
            return self._error("token")  # también la descarga de medios lleva el token
        if path[0] == "blob" and len(path) == 2 and path[1] in self.media:
            blob = self.media[path[1]]  # la descarga: `Location` de una redirección va en headers
            return blob.blob, {**blob.headers}, blob.content if blob.blob == 200 else b""
        if path[0] != GRAPH_VERSION:
            return self._error("no_number", f"Unsupported version {path[0]}")
        match (method, path[1:]):
            case ("POST", [number, "messages"]):
                return self._send(number, body)
            case ("POST", [number, "media"]):  # la subida sigue el mismo `script` que el envío
                return self._send(number, body, upload=True)
            case ("GET", [media]) if media in self.media:  # la consulta: debe traer el número
                if query.get("phone_number_id", [""])[0] not in self.numbers:
                    return self._error("no_number")
                item = self.media[media]
                if item.lookup != 200:
                    reply = {"error": {"message": "Media unavailable", "code": 100}}
                    return item.lookup, {}, json.dumps(reply).encode()
                return self._ok({
                    "messaging_product": "whatsapp", "id": media, "mime_type": item.mime,
                    "file_size": len(item.content), "sha256": "0" * 64,
                    "url": f"https://{item.host}/blob/{media}",
                })  # fmt: skip
            case ("POST", [waba, "subscribed_apps"]) if waba in self.numbers.values():
                outcome = self._next()
                if outcome in ERRORS:
                    return self._error(outcome)
                self.subscribed.append(waba)  # [S4]: sin cuerpo, `{"success": true}`
                return self._lost_or({"success": True}, outcome)
            case ("POST", [number, "smb_app_data"]) if number in self.numbers:
                return self._sync(number, body)
            case ("GET", [number]) if number in self.numbers:
                return self._ok(self._number(number, query))
            case ("GET", [waba, "phone_numbers"]) if waba in self.numbers.values():
                found = [self._number(n, query) for n, w in self.numbers.items() if w == waba]
                return self._ok({"data": found})
        return self._error("no_number")

    def _number(self, number: str, query: dict[str, list[str]]) -> dict[str, Any]:
        found: dict[str, Any] = {
            "id": number, "display_phone_number": DISPLAY_NUMBER,
            "verified_name": "Negocio de prueba", "quality_rating": self.quality,
            "messaging_limit_tier": self.tier,
        }  # fmt: skip
        fields = ",".join(query.get("fields", [])).split(",")
        if "is_on_biz_app" in fields:  # [S1]; fuera de la coexistencia, `false` (SIN CONFIRMAR)
            found["is_on_biz_app"] = number in self.on_biz_app
        if "platform_type" in fields:  # [S1] solo muestra `CLOUD_API`
            found["platform_type"] = "CLOUD_API"
        return found

    def _next(self) -> str:
        """El resultado guionizado de la próxima llamada: corta, tarda o lanza el error."""
        outcome = self.script.popleft() if self.script else "ok"
        if outcome == "cut":
            raise Cut
        if outcome == "timeout":
            raise Timeout
        if outcome == "slow":
            time.sleep(self.slow_seconds)
        return outcome

    def _lost_or(self, payload: dict[str, Any], outcome: str = "ok") -> Response:
        if outcome in LOST:  # Meta ya lo hizo, pero la respuesta se pierde
            raise LOST[outcome]
        return self._ok(payload)

    def _exchange(self, query: dict[str, list[str]]) -> Response:
        """`GET /oauth/access_token` [S4]: el código vale una vez y da el token de negocio."""
        got = {k: v[0] for k, v in query.items() if len(v) == 1}
        if (got.get("client_id"), got.get("client_secret")) != (APP_ID, self.app_secret):
            return self._error("client")
        outcome = self._next()  # un corte o un error del guion no gastan el código
        if outcome in ERRORS:
            return self._error(outcome)
        state = self.codes.get(got.get("code", ""))
        if state != "valid":
            return self._error(f"code_{state}" if state else "code_invalid")
        self.codes[got["code"]] = "used"  # `cut_after`: Meta lo gastó y la respuesta se pierde
        return self._lost_or({"access_token": self.token, "token_type": "bearer"}, outcome)

    def _sync(self, number: str, body: bytes | None) -> Response:
        """`POST /<número>/smb_app_data` [S1]: cada tipo, una sola vez, dentro de las 24 h y en un
        número de la app; se anota antes de una respuesta perdida (`cut_after`)."""
        try:
            sent = json.loads(body or b"")
            kind = sent["sync_type"] if sent["messaging_product"] == "whatsapp" else None
        except ValueError, KeyError, TypeError:
            kind = None
        if kind not in SYNC_TYPES:
            return self._error("no_number", "Invalid parameter")
        outcome = self._next()
        if outcome in ERRORS:
            return self._error(outcome)
        if number not in self.on_biz_app:
            return self._error("not_on_biz_app")
        if not self.sync_open:
            return self._error("sync_expired")
        if (number, kind) in self.syncs:
            return self._error("sync_repeated")
        self.syncs.append((number, kind))
        reply = {"messaging_product": "whatsapp", "request_id": f"SIMSYNC{len(self.syncs):06d}"}
        return self._lost_or(reply, outcome)

    def _send(self, number: str, body: bytes | None, upload: bool = False) -> Response:
        if number not in self.numbers:
            return self._error("no_number")
        outcome = self._next()
        if outcome in ERRORS:
            return self._error(outcome)
        if upload:  # un formulario con el producto y el archivo; el id, de solo dígitos
            form = body or b""
            needed = ("messaging_product", "type", "file")  # como Meta: también el tipo
            if not all(f'name="{n}"'.encode() in form for n in needed):
                return self._error("no_number", "Invalid parameter")
            self.uploads.append(form)
            if outcome in LOST:
                raise LOST[outcome]
            return self._ok({"id": f"{770000 + len(self.uploads)}"})
        try:
            sent = json.loads(body or b"")
            kind = sent["type"]
            valid = sent["messaging_product"] == "whatsapp" and sent["to"] and kind in KINDS
            valid = valid and isinstance(sent[kind][KINDS[kind]], str)
        except ValueError, KeyError, TypeError:
            valid = False
        if not valid:
            return self._error("no_number", "Invalid parameter")
        self.sent.append({"phone_number_id": number, **sent})
        wamid = f"wamid.SIMOUT{len(self.sent):06d}"
        if outcome in LOST:
            raise LOST[outcome]
        return self._ok({
            "messaging_product": "whatsapp",
            "contacts": [{"input": sent["to"], "wa_id": sent["to"]}],
            "messages": [{"id": wamid}],
        })  # fmt: skip

    @staticmethod
    def _ok(payload: dict[str, Any]) -> Response:
        return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()

    @staticmethod
    def _error(name: str, message: str | None = None) -> Response:
        status, code, subcode, title = (ERRORS | SIGNUP_ERRORS)[name]
        error: dict[str, Any] = {
            "message": message or title,
            "type": "OAuthException",
            "code": code,
            "fbtrace_id": "SIMTRACE0001",
        }
        if subcode is not None:
            error["error_subcode"] = subcode
        return status, {"Content-Type": "application/json"}, json.dumps({"error": error}).encode()
