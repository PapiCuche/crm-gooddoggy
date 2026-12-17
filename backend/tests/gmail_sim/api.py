"""El OAuth de Google y la Gmail API v1 falsos (F12-01, ADR-052 §11), con las rutas reales de
`oauth2.googleapis.com` y `gmail.googleapis.com` (no se pisan). De Gmail, por ahora solo el perfil;
el buzón, `messages`, `history`, `attachments` y `send` llegan en F12-01b (#1415). Solo se guarda
el SHA-256 de los tokens. `GET /_sim/state` (sin tokens) y `POST /_sim/then` con
`{"<ruta>": ["429", …]}`: el resultado de las próximas llamadas (y `invalid_grant` en `token`)."""

import hashlib
import html
import json
import re
import secrets
import threading
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from tests.gmail_sim import ADDRESS, CLIENT_ID, CLIENT_SECRET, READONLY, SCOPES

Response = tuple[int, dict[str, str], bytes]  # estado, cabeceras y cuerpo
Grant = tuple[str, int, frozenset[str]]  # "access" o "refresh", la concesión y sus alcances
CONSENT = "/o/oauth2/v2/auth"
API = "/gmail/v1/users/me"
STATUS = {
    400: "INVALID_ARGUMENT", 401: "UNAUTHENTICATED", 403: "PERMISSION_DENIED", 404: "NOT_FOUND",
    429: "RESOURCE_EXHAUSTED", 500: "INTERNAL", 503: "UNAVAILABLE",
}  # fmt: skip
ROUTES = {("POST", "/token"): "token", ("POST", "/revoke"): "revoke",
          ("GET", f"{API}/profile"): "profile"}  # fmt: skip
OUTCOMES = {route: {str(s) for s in STATUS} for route in ROUTES.values()}
OUTCOMES["token"] |= {"invalid_grant"}
# Adonde puede volver el consentimiento: solo esta máquina, con un puerto numérico opcional.
REDIRECT = re.compile(r"https?://(localhost|127\.0\.0\.1)(:[0-9]{1,5})?(/[!-?A-\[\]-~]*)?")


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _json(status: int, payload: Any) -> Response:
    headers = {"Content-Type": "application/json"} | ({"Retry-After": "1"} if status == 429 else {})
    return status, headers, json.dumps(payload).encode()


def _error(status: int, message: str) -> Response:
    """El error de las API de Google: `{"error": {"code", "message", "status"}}`."""
    return _json(status, {"error": {"code": status, "message": message, "status": STATUS[status]}})


def _oauth(status: int, error: str) -> Response:
    return _json(status, {"error": error, "error_description": error})


def _one(fields: dict[str, list[str]], name: str) -> str:
    return (fields.get(name) or [""])[-1]


class FakeGmail:
    """Una app OAuth (`CLIENT_ID`) y un buzón (`ADDRESS`); `handle` toma un cerrojo."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.codes: dict[str, tuple[frozenset[str], str]] = {}  # digest → (alcances, redirect)
        self.tokens: dict[str, Grant] = {}  # digest → (tipo, concesión, alcances)
        self.granted: frozenset[str] = frozenset()  # lo ya concedido (autorización incremental)
        self.script: dict[str, list[str]] = {route: [] for route in OUTCOMES}
        self.grants = 0

    def then(self, route: str, *outcomes: str) -> None:
        self.then_all({route: list(outcomes)})

    def then_all(self, wanted: dict[str, list[str]]) -> None:
        """Todas las rutas y resultados se validan antes de aplicar ninguno."""
        if not all(r in OUTCOMES and set(o) <= OUTCOMES[r] for r, o in wanted.items()):
            raise ValueError("ruta o resultado desconocido")
        for route, outcomes in wanted.items():
            self.script[route].extend(outcomes)

    def handle(
        self, method: str, target: str, headers: dict[str, str], body: bytes | None
    ) -> Response:
        try:
            parts = urlsplit(target)
        except ValueError:  # p. ej., un corchete suelto
            return _error(400, "URL no válida")
        query = parse_qs(parts.query)
        form = {**query, **parse_qs((body or b"").decode("utf-8", "replace"))}
        with self.lock:
            if parts.path == CONSENT and method in ("GET", "POST"):
                return self._consent(method, form)
            if parts.path.startswith("/_sim/"):
                return self._admin(method, parts.path, body)
            return self._api(method, parts.path, form, headers)

    def _api(
        self, method: str, path: str, form: dict[str, list[str]], headers: dict[str, str]
    ) -> Response:
        route = ROUTES.get((method, path))
        if not route:
            return _error(404, "Not Found")
        forced = self.script[route].pop(0) if self.script[route] else ""
        if forced.isdigit():
            return _error(int(forced), "Error simulado")
        if route == "token":
            return self._token(form, forced)
        if route == "revoke":
            return self._revoke(form)
        auth = next((v for k, v in headers.items() if k.lower() == "authorization"), "")
        grant = self.tokens.get(_digest(auth.removeprefix("Bearer ")), ("", 0, frozenset()))
        if not auth.startswith("Bearer ") or grant[0] != "access":
            return _error(401, "Request had invalid authentication credentials.")
        if READONLY not in grant[2]:
            return _error(403, "Request had insufficient authentication scopes.")
        totals = {"messagesTotal": 0, "threadsTotal": 0, "historyId": "100000"}
        return _json(200, {"emailAddress": ADDRESS, **totals})  # `users.getProfile`

    def _consent(self, method: str, form: dict[str, list[str]]) -> Response:
        """La pantalla falsa: «Permitir todo», «Solo lectura» (concesión parcial) o «Denegar»."""
        redirect, state = _one(form, "redirect_uri"), _one(form, "state")
        scopes = frozenset(_one(form, "scope").split())
        if _one(form, "client_id") != CLIENT_ID:
            return _html(401, "Error 401: invalid_client")
        if not REDIRECT.fullmatch(redirect):  # sin `\`, `@`, espacios, controles ni no ASCII
            return _html(400, "Error 400: redirect_uri_mismatch")
        if _one(form, "response_type") != "code" or not scopes or not scopes <= SCOPES:
            return _html(400, "Error 400: invalid_scope")
        if method == "GET":
            keep = ("client_id", "redirect_uri", "response_type", "scope", "state",
                    "include_granted_scopes")  # fmt: skip
            hidden = "".join(f'<input type="hidden" name="{name}" value="'
                             f'{html.escape(_one(form, name))}">' for name in keep)  # fmt: skip
            asked = "".join(f"<li>{html.escape(scope)}</li>" for scope in sorted(scopes))
            buttons = "".join(f'<button name="choice" value="{value}">{label}</button>' for value,
                              label in (("all", "Permitir todo"), ("read", "Solo lectura"),
                                        ("deny", "Denegar")))  # fmt: skip
            return _html(200, f'<p>{ADDRESS}</p><ul>{asked}</ul><form method="post">{hidden}'
                         f"{buttons}</form>")  # fmt: skip
        choice = _one(form, "choice")
        granted = scopes if choice == "all" else scopes & {READONLY} if choice == "read" else None
        if not granted:
            return _back(redirect, error="access_denied", state=state)
        if _one(form, "include_granted_scopes") == "true":
            granted |= self.granted
        self.granted |= granted
        code = "gsim-code-" + secrets.token_urlsafe(24)
        self.codes[_digest(code)] = (granted, redirect)
        return _back(redirect, code=code, scope=" ".join(sorted(granted)), state=state)

    def _token(self, form: dict[str, list[str]], forced: str) -> Response:
        if (_one(form, "client_id"), _one(form, "client_secret")) != (CLIENT_ID, CLIENT_SECRET):
            return _oauth(401, "invalid_client")
        kind, refresh = _one(form, "grant_type"), ""
        if kind == "authorization_code":
            code = self.codes.pop(_digest(_one(form, "code")), None)  # vale una sola vez
            if forced or not code or code[1] != _one(form, "redirect_uri"):
                return _oauth(400, "invalid_grant")
            self.grants += 1
            scopes, grant = code[0], self.grants
            refresh = "gsim-rt-" + secrets.token_urlsafe(32)
            self.tokens[_digest(refresh)] = ("refresh", grant, scopes)
        elif kind == "refresh_token":
            kept = self.tokens.get(_digest(_one(form, "refresh_token")))
            if forced or not kept or kept[0] != "refresh":
                return _oauth(400, "invalid_grant")
            _, grant, scopes = kept
        else:
            return _oauth(400, "unsupported_grant_type")
        access = "gsim-at-" + secrets.token_urlsafe(32)
        self.tokens[_digest(access)] = ("access", grant, scopes)
        reply = {"access_token": access, "expires_in": 3599, "scope": " ".join(sorted(scopes)),
                 "token_type": "Bearer"}  # fmt: skip
        return _json(200, {**reply, "refresh_token": refresh} if refresh else reply)

    def _revoke(self, form: dict[str, list[str]]) -> Response:
        """Revocar un token (de acceso o de refresco) revoca toda su concesión."""
        kept = self.tokens.get(_digest(_one(form, "token")))
        if not kept:
            return _oauth(400, "invalid_token")
        self.tokens = {k: v for k, v in self.tokens.items() if v[1] != kept[1]}
        self.granted = frozenset()
        return _json(200, {})

    def _admin(self, method: str, path: str, body: bytes | None) -> Response:
        if (method, path) == ("GET", "/_sim/state"):  # nunca tokens: solo cuántos hay
            return _json(200, {"tokens": len(self.tokens), "granted": sorted(self.granted)})
        if (method, path) == ("POST", "/_sim/then"):
            try:
                wanted = json.loads(body or b"{}")
                self.then_all(wanted if isinstance(wanted, dict) else {"": []})
            except ValueError, AttributeError, TypeError:
                return _error(400, "resultado desconocido")
            return _json(200, {r: s for r, s in self.script.items() if s})
        return _error(404, "Not Found")


def _html(status: int, inner: str) -> Response:
    page = f"<!doctype html><meta charset=utf-8><title>Gmail sim</title>{inner}".encode()
    return status, {"Content-Type": "text/html; charset=utf-8", "X-Frame-Options": "DENY"}, page


def _back(redirect: str, **params: str) -> Response:
    """302 de vuelta a la app, como Google: `code`, `scope` y `state`, o `error` y `state`."""
    return 302, {"Location": redirect + ("&" if "?" in redirect else "?") + urlencode(params)}, b""
