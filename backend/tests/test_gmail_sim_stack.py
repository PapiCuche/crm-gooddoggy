"""F12-01: el simulador de Gmail servido por http. La excepción de `core.http` (ADR-041) sigue
siendo solo de Graph: con `GMAIL_SIMULATOR_URL` puesta, ni Google ni Graph llegan al simulador de
Gmail (llevarle Google es F12-01c, tras la decisión del propietario en #1299). Servidores reales
en loopback; sin base de datos."""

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
from urllib.request import urlopen

import pytest

from core import http
from tests import gmail_sim
from tests.gmail_sim import ADDRESS, CLIENT_ID, CLIENT_SECRET
from tests.gmail_sim.api import CONSENT, FakeGmail
from tests.gmail_sim.server import BODY_MAX, serve
from tests.meta_sim import GRAPH_VERSION
from tests.meta_sim.graph import TEST_TOKEN
from tests.meta_sim.social import PAGE_ID
from tests.test_gmail_simulator import BOTH, REDIRECT
from tests.test_http import resolving_to
from tests.test_meta_sim_stack import sim

__all__ = ["sim"]  # la fixture del simulador de Meta, para pytest
GOOGLE = ("oauth2.googleapis.com", "gmail.googleapis.com")
GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}/{PAGE_ID}"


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


def test_the_server_runs_the_oauth_flow_and_the_profile(gmail: SimpleNamespace) -> None:
    """El navegador (consentimiento) y el canje, por http y directo al simulador."""
    consent = {"client_id": CLIENT_ID, "redirect_uri": REDIRECT, "response_type": "code",
               "scope": BOTH, "state": "e", "choice": "all"}  # fmt: skip
    body = urlencode(consent)
    with socket.create_connection(("127.0.0.1", int(gmail.origin.rsplit(":", 1)[1])), 5) as conn:
        conn.sendall(f"POST {CONSENT} HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\n"
                     f"Connection: close\r\n\r\n{body}".encode())  # fmt: skip
        head = conn.recv(4096).decode()
    assert head.startswith("HTTP/1.1 302") and f"Location: {REDIRECT}?code=" in head
    code = head.split("code=", 1)[1].split("&", 1)[0]
    form = {"grant_type": "authorization_code", "code": code, "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET, "redirect_uri": REDIRECT}  # fmt: skip
    with urlopen(f"{gmail.origin}/token", urlencode(form).encode(), timeout=5) as reply:  # noqa: S310
        token = json.loads(reply.read())["access_token"]
    auth = {"Authorization": f"Bearer {token}"}
    status, _, payload = gmail.sim.fake.handle("GET", "/gmail/v1/users/me/profile", auth, None)
    assert status == 200 and json.loads(payload)["emailAddress"] == ADDRESS


@pytest.mark.parametrize("url", [f"https://{host}/token" for host in GOOGLE] + [GRAPH])
def test_core_http_never_sends_google_or_graph_to_the_gmail_simulator(
    gmail: SimpleNamespace, settings: Any, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    """Con `DEBUG`, la variable y los hosts en la allowlist: la política normal (DNS a loopback:
    bloqueado). La excepción de ADR-041 sigue siendo solo de Graph, hacia su propio simulador."""
    settings.DEBUG, settings.GMAIL_SIMULATOR_URL = True, gmail.origin
    settings.META_GRAPH_SIMULATOR_URL = ""
    settings.HTTP_ALLOWED_HOSTS = [*GOOGLE, "graph.facebook.com"]
    monkeypatch.setattr(socket, "getaddrinfo", resolving_to("127.0.0.1"))
    with pytest.raises(http.NonPublicAddress):
        http.request("POST", url, body=b"x")
    assert gmail.sim.paths == []


def test_graph_still_reaches_only_the_meta_simulator(
    gmail: SimpleNamespace, sim: SimpleNamespace, settings: Any
) -> None:
    settings.DEBUG, settings.HTTP_ALLOWED_HOSTS = True, ["graph.facebook.com"]
    settings.META_GRAPH_SIMULATOR_URL, settings.GMAIL_SIMULATOR_URL = sim.origin, gmail.origin
    graph = http.request("GET", GRAPH, headers={"Authorization": f"Bearer {TEST_TOKEN}"})
    assert json.loads(graph.data)["id"] == PAGE_ID and gmail.sim.paths == []


def test_the_server_refuses_a_body_without_length_or_too_large(gmail: SimpleNamespace) -> None:
    port = int(gmail.origin.rsplit(":", 1)[1])
    too_big = f"Content-Length: {BODY_MAX + 1}"
    for head in ("Transfer-Encoding: chunked", too_big, "Content-Length: -1",
                 "Content-Length: 0000000001", "Content-Length: ²"):  # fmt: skip
        with socket.create_connection(("127.0.0.1", port), 5) as conn:
            conn.sendall(f"POST /token HTTP/1.1\r\nHost: x\r\n{head}\r\n\r\n".encode("latin-1"))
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
