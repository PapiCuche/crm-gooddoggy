"""F12-01 (ADR-052 §11, patrón de ADR-041): `core.http` manda al simulador de Gmail solo
`oauth2.googleapis.com` y `gmail.googleapis.com`, y solo con `DEBUG` y `GMAIL_SIMULATOR_URL`,
después de `check_url`; Graph sigue yendo solo al de Meta. Servidores reales en loopback; sin base
de datos."""

import ast
import json
import socket
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

import pytest

from core import http
from tests import gmail_sim
from tests.gmail_sim import ADDRESS, CLIENT_ID, CLIENT_SECRET
from tests.gmail_sim.api import FakeGmail
from tests.gmail_sim.server import BODY_MAX, serve
from tests.meta_sim import GRAPH_VERSION
from tests.meta_sim.graph import TEST_TOKEN
from tests.meta_sim.social import PAGE_ID
from tests.test_gmail_simulator import REDIRECT, consent
from tests.test_http import resolving_to
from tests.test_meta_sim_stack import sim
from tests.test_settings import load_production

GOOGLE = ("oauth2.googleapis.com", "gmail.googleapis.com")
PROFILE = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
TOKEN = "https://oauth2.googleapis.com/token"  # noqa: S105 — una URL
GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}/{PAGE_ID}"
LOOKALIKES = (
    "gmail.googleapis.com.evil.test", "x.gmail.googleapis.com", "googleapis.com",
    "www.googleapis.com", "accounts.google.com", "oauth2.googleapis.co",
)  # fmt: skip
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
__all__ = ["sim"]  # la fixture del simulador de Meta, para pytest


class Seen:
    """El simulador de Gmail, anotando cada ruta que le llega."""

    def __init__(self) -> None:
        self.fake, self.paths = FakeGmail(), list[str]()

    def handle(self, method: str, target: str, headers: dict[str, str], body: bytes | None) -> Any:
        self.paths.append(target)
        return self.fake.handle(method, target, headers, body)


@pytest.fixture
def gmail() -> Iterator[SimpleNamespace]:
    server = serve("127.0.0.1", 0, seen := Seen())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(sim=seen, origin=f"http://127.0.0.1:{server.server_port}")
    server.shutdown()
    server.server_close()


@pytest.fixture
def local(gmail: SimpleNamespace, settings: Any) -> SimpleNamespace:
    """El modo del stack local con el simulador de Gmail, como `config.settings.local`."""
    settings.DEBUG, settings.GMAIL_SIMULATOR_URL = True, gmail.origin
    settings.HTTP_ALLOWED_HOSTS = [*GOOGLE, *LOOKALIKES, "graph.facebook.com"]
    return gmail


def test_in_local_mode_google_oauth_and_gmail_reach_the_simulator(local: SimpleNamespace) -> None:
    code = consent(local.sim.fake, "all")["code"]  # el navegador, directo al simulador
    form = {"grant_type": "authorization_code", "code": code, "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET, "redirect_uri": REDIRECT}  # fmt: skip
    reply = http.request("POST", TOKEN, headers=FORM, body=urlencode(form).encode())
    token = json.loads(reply.data)["access_token"]
    auth = {"Authorization": f"Bearer {token}"}
    assert json.loads(http.request("GET", PROFILE, headers=auth).data)["emailAddress"] == ADDRESS
    assert http.request("GET", f"{PROFILE}?prettyPrint=false", headers=auth).status == 200
    path = "/gmail/v1/users/me/profile"  # la misma ruta y la misma consulta
    assert local.sim.paths == ["/token", path, f"{path}?prettyPrint=false"]


@pytest.mark.parametrize(
    "url",
    [
        "{origin}/gmail/v1/users/me/profile",  # el simulador mismo: http y loopback
        "https://127.0.0.1:{port}/token",
        "http://gmail.googleapis.com/gmail/v1/users/me/profile",
        "https://gmail.googleapis.com:8443/gmail/v1/users/me/profile",
        "https://user:pw@oauth2.googleapis.com/token",
        "https://oauth2.googleapis.com\\@x/token",
    ],
)
def test_in_local_mode_every_other_destination_keeps_the_policy(
    local: SimpleNamespace, url: str
) -> None:
    port = local.origin.rsplit(":", 1)[1]
    with pytest.raises(http.BlockedDestination):
        http.request("GET", url.format(origin=local.origin, port=port))
    assert local.sim.paths == []


@pytest.mark.parametrize("host", LOOKALIKES)
def test_in_local_mode_only_the_exact_google_hosts_go_to_the_simulator(
    local: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    """En la allowlist y con un nombre parecido: la política normal (DNS a loopback: bloqueado)."""
    monkeypatch.setattr(socket, "getaddrinfo", resolving_to("127.0.0.1"))
    with pytest.raises(http.NonPublicAddress):
        http.request("GET", f"https://{host}/gmail/v1/users/me/profile")
    assert local.sim.paths == [] and http._simulated(f"https://{host}/token") is None


@pytest.mark.parametrize("host", GOOGLE)
def test_in_local_mode_google_still_has_to_pass_check_url_first(
    local: SimpleNamespace, settings: Any, host: str
) -> None:
    settings.HTTP_ALLOWED_HOSTS = ["graph.facebook.com"]
    with pytest.raises(http.BlockedDestination):
        http.request("POST", f"https://{host}/token", body=b"x")
    assert local.sim.paths == []


@pytest.mark.parametrize(("debug", "configured"), [(False, True), (True, False)])
@pytest.mark.parametrize("url", [TOKEN, PROFILE])
def test_outside_local_mode_google_keeps_the_policy(
    gmail: SimpleNamespace, settings: Any, monkeypatch: pytest.MonkeyPatch, debug: bool,
    configured: bool, url: str,
) -> None:  # fmt: skip
    """Sin `DEBUG` (production) o sin el ajuste, Google sale a su host con IP pública: aquí
    resuelve a loopback, así que se bloquea, y el simulador no recibe nada."""
    settings.DEBUG, settings.HTTP_ALLOWED_HOSTS = debug, list(GOOGLE)
    settings.GMAIL_SIMULATOR_URL = gmail.origin if configured else ""
    monkeypatch.setattr(socket, "getaddrinfo", resolving_to("127.0.0.1"))
    with pytest.raises(http.NonPublicAddress):
        http.request("GET", url)
    assert gmail.sim.paths == []


def test_the_production_settings_never_simulate_even_with_debug_forced(
    monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    production: Any = load_production(monkeypatch, HTTP_ALLOWED_HOSTS=",".join(GOOGLE))
    settings.DEBUG = True  # aunque alguien lo forzara: production no tiene ningún origen
    settings.GMAIL_SIMULATOR_URL = production.GMAIL_SIMULATOR_URL
    settings.META_GRAPH_SIMULATOR_URL = production.META_GRAPH_SIMULATOR_URL
    assert set(http._simulators().values()) == {""}
    for url in (TOKEN, PROFILE, GRAPH):
        assert http._simulated(url) is None


def test_the_meta_simulator_is_unchanged_and_never_receives_google(
    gmail: SimpleNamespace, sim: SimpleNamespace, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cada host, a su simulador; con uno solo encendido, el otro sigue la política normal."""
    settings.DEBUG, settings.HTTP_ALLOWED_HOSTS = True, [*GOOGLE, "graph.facebook.com"]
    settings.META_GRAPH_SIMULATOR_URL, settings.GMAIL_SIMULATOR_URL = sim.origin, gmail.origin
    graph = http.request("GET", GRAPH, headers={"Authorization": f"Bearer {TEST_TOKEN}"})
    assert json.loads(graph.data)["id"] == PAGE_ID
    assert http.request("GET", PROFILE).status == 401
    assert [c["path"] for c in sim.graph.page.calls] == [f"/{GRAPH_VERSION}/{PAGE_ID}"]
    assert gmail.sim.paths == ["/gmail/v1/users/me/profile"]
    monkeypatch.setattr(socket, "getaddrinfo", resolving_to("127.0.0.1"))
    for meta_origin, gmail_origin, blocked in (
        (sim.origin, "", PROFILE),
        ("", gmail.origin, GRAPH),
    ):
        settings.META_GRAPH_SIMULATOR_URL, settings.GMAIL_SIMULATOR_URL = meta_origin, gmail_origin
        with pytest.raises(http.NonPublicAddress):
            http.request("GET", blocked)
    assert len(sim.graph.page.calls) == 1 and len(gmail.sim.paths) == 1


def test_the_server_refuses_a_body_without_length_or_too_large(gmail: SimpleNamespace) -> None:
    port = int(gmail.origin.rsplit(":", 1)[1])
    for head in (
        "Transfer-Encoding: chunked",
        f"Content-Length: {BODY_MAX + 1}",
        "Content-Length: -1",
    ):
        with socket.create_connection(("127.0.0.1", port), 5) as conn:
            conn.sendall(f"POST /token HTTP/1.1\r\nHost: x\r\n{head}\r\n\r\n".encode())
            assert conn.recv(64).startswith(b"HTTP/1.1 413")
    assert gmail.sim.paths == []


def test_the_simulator_needs_only_the_standard_library() -> None:
    """El contenedor `gmail-sim` solo monta `tests/gmail_sim`: nada de `core` ni Django."""
    for path in Path(gmail_sim.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import | ast.ImportFrom):
                names = [str(getattr(node, "module", None) or a.name) for a in node.names]
                for name in names:
                    allowed = name.startswith("tests.gmail_sim")
                    assert allowed or name.split(".")[0] in sys.stdlib_module_names, path.name
