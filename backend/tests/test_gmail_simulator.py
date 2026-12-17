"""F12-01 (ADR-052 §11): la Gmail API y el OAuth de Google falsos de `tests/gmail_sim`, llamados en
proceso. Sin red ni base de datos; el paso por `core.http`, en `test_gmail_sim_stack`."""

import html
import json
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from tests.gmail_sim import ADDRESS, CLIENT_ID, CLIENT_SECRET, READONLY, SEND
from tests.gmail_sim.api import API, CONSENT, FakeGmail

REDIRECT = "http://localhost:8080/api/mail/oauth/callback"
BOTH = f"{READONLY} {SEND}"


@pytest.fixture
def fake() -> FakeGmail:
    return FakeGmail()


def call(
    fake: FakeGmail, method: str, path: str, token: str = "", body: Any = None, **query: Any
) -> tuple[int, Any, dict[str, str]]:
    target = path + (f"?{urlencode(query, doseq=True)}" if query else "")
    data = body if isinstance(body, bytes | None) else urlencode(body).encode()
    status, headers, payload = fake.handle(
        method, target, {"Authorization": f"Bearer {token}"} if token else {}, data
    )
    is_json = headers.get("Content-Type") == "application/json"
    return status, json.loads(payload) if is_json else payload.decode(), headers


def consent(fake: FakeGmail, choice: str, scope: str = BOTH, **extra: str) -> dict[str, str]:
    """El botón de la pantalla: los parámetros con los que Google vuelve a `redirect_uri`."""
    form = {"client_id": CLIENT_ID, "redirect_uri": REDIRECT, "response_type": "code",
            "scope": scope, "state": "estado-1", "choice": choice, **extra}  # fmt: skip
    status, _, headers = call(fake, "POST", CONSENT, body=form)
    assert status == 302 and headers["Location"].startswith(f"{REDIRECT}?")
    return {k: v[0] for k, v in parse_qs(urlsplit(headers["Location"]).query).items()}


def exchange(fake: FakeGmail, code: str, **extra: str) -> tuple[int, Any]:
    form = {"grant_type": "authorization_code", "code": code, "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET, "redirect_uri": REDIRECT, **extra}  # fmt: skip
    status, reply, _ = call(fake, "POST", "/token", body=form)
    return status, reply


def tokens(fake: FakeGmail, choice: str = "all", scope: str = BOTH) -> dict[str, Any]:
    status, reply = exchange(fake, consent(fake, choice, scope)["code"])
    assert status == 200
    return dict(reply)


def test_the_consent_page_offers_three_choices_and_escapes_what_it_reflects(
    fake: FakeGmail,
) -> None:
    hostile = '"><script>alert(1)</script>'
    query = {"client_id": CLIENT_ID, "redirect_uri": REDIRECT, "response_type": "code",
             "scope": BOTH, "state": hostile}  # fmt: skip
    status, page, headers = call(fake, "GET", CONSENT, **query)
    assert status == 200 and headers["X-Frame-Options"] == "DENY"
    for label in ("Permitir todo", "Solo lectura", "Denegar"):
        assert label in page
    assert hostile not in page and html.escape(hostile) in page


@pytest.mark.parametrize(
    ("field", "value", "status", "error"),
    [
        ("client_id", "otro-cliente", 401, "invalid_client"),
        ("redirect_uri", "https://atacante.example/cb", 400, "redirect_uri_mismatch"),
        ("redirect_uri", "javascript:alert(1)//localhost", 400, "redirect_uri_mismatch"),
        ("redirect_uri", "http://localhost.atacante.example/cb", 400, "redirect_uri_mismatch"),
        ("redirect_uri", "http://atacante.example\\@localhost/cb", 400, "redirect_uri_mismatch"),
        ("redirect_uri", "http://atacante.example@localhost/cb", 400, "redirect_uri_mismatch"),
        ("redirect_uri", "http://localhost/cb\r\nSet-Cookie: x=1", 400, "redirect_uri_mismatch"),
        ("redirect_uri", "http://localhost:80a/cb", 400, "redirect_uri_mismatch"),
        ("redirect_uri", "http://localhost/c b", 400, "redirect_uri_mismatch"),
        ("redirect_uri", "http://localhost/a\\b", 400, "redirect_uri_mismatch"),
        ("redirect_uri", "http://localhost/a@b", 400, "redirect_uri_mismatch"),
        ("redirect_uri", "http://localhost/caf\u00e9", 400, "redirect_uri_mismatch"),
        ("scope", "https://mail.google.com/", 400, "invalid_scope"),
        ("scope", f"{READONLY} https://www.googleapis.com/auth/gmail.modify", 400, "invalid_scope"),
        ("scope", "", 400, "invalid_scope"),
        ("response_type", "token", 400, "invalid_scope"),
    ],
)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_the_consent_refuses_a_bad_request_without_redirecting_or_issuing_a_code(
    fake: FakeGmail, method: str, field: str, value: str, status: int, error: str
) -> None:
    form = {"client_id": CLIENT_ID, "redirect_uri": REDIRECT, "response_type": "code",
            "scope": BOTH, "state": "e", "choice": "all", field: value}  # fmt: skip
    found = call(fake, method, CONSENT, **({"body": form} if method == "POST" else form))
    assert found[0] == status and error in found[1] and "Location" not in found[2]
    assert fake.codes == {} and fake.granted == frozenset()


def test_deny_and_a_read_only_grant_without_readonly_return_access_denied(fake: FakeGmail) -> None:
    assert consent(fake, "deny") == {"error": "access_denied", "state": "estado-1"}
    assert consent(fake, "read", scope=SEND) == {"error": "access_denied", "state": "estado-1"}
    assert consent(fake, "otra") == {"error": "access_denied", "state": "estado-1"}
    assert fake.codes == {}


def test_a_full_grant_gives_both_scopes_and_a_partial_one_only_readonly(fake: FakeGmail) -> None:
    full = tokens(fake)
    assert full["scope"] == f"{READONLY} {SEND}" and full["token_type"] == "Bearer"  # noqa: S105
    assert full["refresh_token"].startswith("gsim-rt-") and full["expires_in"] == 3599
    partial = tokens(fake, "read")
    assert partial["scope"] == READONLY
    assert call(fake, "GET", f"{API}/profile", partial["access_token"])[0] == 200
    only_send = tokens(fake, "all", SEND)["access_token"]  # leer exige `gmail.readonly`
    refused = call(fake, "GET", f"{API}/profile", only_send)
    assert refused[0] == 403 and refused[1]["error"]["status"] == "PERMISSION_DENIED"
    _, profile, _ = call(fake, "GET", f"{API}/profile", full["access_token"])
    assert profile == {"emailAddress": ADDRESS, "messagesTotal": 0, "threadsTotal": 0,
                       "historyId": "100000"}  # fmt: skip


def test_incremental_authorization_keeps_what_was_granted(fake: FakeGmail) -> None:
    assert tokens(fake, "all", READONLY)["scope"] == READONLY
    added = consent(fake, "all", SEND, include_granted_scopes="true")
    assert added["scope"] == BOTH
    assert consent(fake, "all", SEND)["scope"] == SEND  # sin la marca, solo lo pedido


def test_a_code_works_once_and_only_with_its_redirect_and_the_right_client(fake: FakeGmail) -> None:
    code = consent(fake, "all")["code"]
    wrong = exchange(fake, code, client_secret="otro-secreto")  # noqa: S106 — ficticio
    assert wrong == (401, {"error": "invalid_client", "error_description": "invalid_client"})
    assert exchange(fake, code, redirect_uri=f"{REDIRECT}x")[1]["error"] == "invalid_grant"
    assert exchange(fake, code)[1]["error"] == "invalid_grant"  # el fallo de arriba lo gastó
    again = consent(fake, "all")["code"]
    assert exchange(fake, again)[0] == 200
    assert exchange(fake, again)[1]["error"] == "invalid_grant"
    status, reply = exchange(fake, "x", grant_type="password")
    assert (status, reply["error"]) == (400, "unsupported_grant_type")


def test_refresh_and_a_forced_invalid_grant(fake: FakeGmail) -> None:
    first = tokens(fake)
    form = {"grant_type": "refresh_token", "refresh_token": first["refresh_token"],
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}  # fmt: skip
    fake.then("token", "invalid_grant")
    assert call(fake, "POST", "/token", body=form)[1]["error"] == "invalid_grant"
    status, reply, _ = call(fake, "POST", "/token", body=form)
    assert status == 200 and "refresh_token" not in reply and reply["scope"] == BOTH
    assert call(fake, "GET", f"{API}/profile", reply["access_token"])[0] == 200
    form["refresh_token"] = reply["access_token"]  # un token de acceso no refresca
    assert call(fake, "POST", "/token", body=form)[1]["error"] == "invalid_grant"


@pytest.mark.parametrize("which", ["access_token", "refresh_token"])
def test_revoking_either_token_revokes_the_whole_grant(fake: FakeGmail, which: str) -> None:
    other = tokens(fake)
    grant = tokens(fake)
    assert call(fake, "POST", "/revoke", body={"token": grant[which]})[0] == 200
    assert call(fake, "GET", f"{API}/profile", grant["access_token"])[0] == 401
    form = {"grant_type": "refresh_token", "refresh_token": grant["refresh_token"],
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}  # fmt: skip
    assert call(fake, "POST", "/token", body=form)[1]["error"] == "invalid_grant"
    assert call(fake, "GET", f"{API}/profile", other["access_token"])[0] == 200  # otra concesión
    again = call(fake, "POST", "/revoke", body={"token": grant[which]})
    assert again[1]["error"] == "invalid_token"


def test_the_simulator_keeps_only_digests_of_tokens_and_never_shows_them(fake: FakeGmail) -> None:
    grant = tokens(fake)
    code = consent(fake, "all")["code"]
    kept = repr(vars(fake))
    _, state, _ = call(fake, "GET", "/_sim/state")
    for secret in (grant["access_token"], grant["refresh_token"], code):
        assert secret not in kept and secret not in json.dumps(state)
    assert state["tokens"] == 2 and state["granted"] == sorted([READONLY, SEND])


@pytest.mark.parametrize(
    "header", ["", "Bearer ", "Bearer otro", "Basic {access}", "Bearer {refresh}", "{access}"]
)
def test_gmail_needs_a_valid_access_token(fake: FakeGmail, header: str) -> None:
    grant = tokens(fake)
    value = header.format(access=grant["access_token"], refresh=grant["refresh_token"])
    status, _, payload = fake.handle("GET", f"{API}/profile", {"Authorization": value}, None)
    assert status == 401 and json.loads(payload)["error"]["status"] == "UNAUTHENTICATED"
    assert fake.handle("GET", f"{API}/profile", {}, None)[0] == 401


@pytest.mark.parametrize("route", ["profile", "token", "revoke"])
@pytest.mark.parametrize("outcome", ["429", "500", "503"])
def test_errors_are_injected_per_route_once(fake: FakeGmail, route: str, outcome: str) -> None:
    token = tokens(fake)["access_token"]
    fake.then(route, outcome)
    paths = {"profile": f"{API}/profile", "token": "/token", "revoke": "/revoke"}
    method = "GET" if route == "profile" else "POST"
    status, reply, headers = call(fake, method, paths[route], token)
    assert status == int(outcome) and reply["error"]["code"] == int(outcome)
    assert (headers.get("Retry-After") == "1") is (outcome == "429")
    assert call(fake, "GET", f"{API}/profile", token)[0] == 200  # solo una vez
    assert fake.script[route] == []


def test_the_admin_routes_refuse_unknown_outcomes(fake: FakeGmail) -> None:
    wanted: Any
    for wanted in ({"profile": ["invalid_grant"]}, {"nada": ["429"]}, {"token": ["302"]}, [],
                   {"token": ["429"], "nada": ["429"]}, {"token": [["429"]]}):  # fmt: skip
        assert call(fake, "POST", "/_sim/then", body=json.dumps(wanted).encode())[0] == 400
    assert fake.script["token"] == []  # nada aplicado a medias
    ok = call(fake, "POST", "/_sim/then", body=json.dumps({"profile": ["404"]}).encode())
    assert ok[1] == {"profile": ["404"]} and fake.script["token"] == []
    assert fake.handle("GET", "http://[x/token", {}, None)[0] == 400  # URL no válida
    assert call(fake, "GET", "/_sim/state")[1] == {"tokens": 0, "granted": []}
    for path in ("/_sim/nada", "/gmail/v1/users/otro/profile", f"{API}/messages", "/token"):
        assert call(fake, "GET", path)[0] == 404
