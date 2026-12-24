"""MEDIA-04a (ADR-054 §3, §9, D-MEDIA-10): la CDN de Meta sin token en `core.http` y la lista
`META_CDN_HOSTS` (`env.cdn_hosts`). Sin red ni base: un gestor falso hace de urllib3."""

import io
import socket
from typing import Any
from urllib.parse import urlsplit

import pytest
import urllib3
from django.core.exceptions import ImproperlyConfigured
from urllib3.exceptions import ProtocolError

from config import env
from core import http
from tests.meta_sim.social import CDN_HOST
from tests.test_http_download import Manager, serve

URL = f"https://{CDN_HOST}/v/t1/abc.jpg?oh=SECRETO&oe=1"
FAMILY = (".fbcdn.net",)
REFUSED = [
    "https://evilfbcdn.net/a", "https://fbcdn.net.evil.com/a", "https://x.fbcdn.net./a",
    "https://X.FBCDN.NET/a", "https://x.FBcdn.net/a", "https://xn--fbcdn-9za.net/a",
    "https://xn--80ak6aa92e.fbcdn.net/a", "https://x.fbcdn.netа/a", "https://1.2.3.4/a",
    "https://[2a03:2880::1]/a", "https://x%2efbcdn.net/a", "https://x.fbcdn%2enet/a",
    "https://a@x.fbcdn.net/a", "https://a:b@x.fbcdn.net/a", "https://x.fbcdn.net:80/a",
    "https://x.fbcdn.net:8443/a", "https://x.fbcdn.net\\@evil.com/a", "https://x.fbcdn.net\t/a",
    "http://x.fbcdn.net/a", "https://x.fbcdn.net/a#frag", f"https://x.fbcdn.net/{'a' * 2048}",
    "https://lookaside.fbsbx.com/ig_messaging_cdn/?asset_id=1", "https://graph.facebook.com/a",
    "//x.fbcdn.net/a", "https://x.fbcdn.net@evil.com/a", "https://evil.com/x.fbcdn.net",
    "https://a%25.fbcdn.net/a", "https://a%ff.fbcdn.net/a", "https://x..fbcdn.net/a",
    "https://x_y.fbcdn.net/a", f"https://{'a' * 64}.fbcdn.net/a", "https://-a.fbcdn.net/a",
    "https://a-.fbcdn.net/a", "https://-.fbcdn.net/a", f"https://b{'a.' * 122}fbcdn.net/a",
]  # fmt: skip
ACCEPTED = [
    f"https://{'a' * 63}.{'b' * 63}.{'c' * 63}.{'d' * 51}.fbcdn.net/a",
    "https://fbcdn.net/a",
    f"https://{CDN_HOST}/a?b=1",
    "https://x.fbcdn.net:443/a",
]


@pytest.fixture(autouse=True)
def cdn(settings: Any) -> None:
    settings.META_CDN_HOSTS = FAMILY


@pytest.mark.parametrize("url", REFUSED)
def test_every_look_alike_or_malformed_cdn_url_is_refused_with_no_url_or_host_in_the_error(
    url: str,
) -> None:
    with pytest.raises(http.BlockedDestination) as caught:
        http.check_cdn_url(url)
    assert caught.value.__cause__ is None and "fbcdn" not in repr(caught.value.args)


def test_when_the_two_parsers_read_a_different_host_the_url_is_refused() -> None:
    for url in ("https://evil.com\\@x.fbcdn.net/a", "https://x.fbcdn.net#@evil.com/"):
        hosts = {urlsplit(url).hostname, urllib3.util.parse_url(url).host}
        with pytest.raises(http.BlockedDestination):
            http.check_cdn_url(url)
        assert len(hosts) == 2 or "#" in url  # de verdad discrepan (o los frena el fragmento)


@pytest.mark.parametrize("url", ACCEPTED)
def test_the_family_matches_only_at_a_label_boundary_and_both_parsers_read_the_same_host(
    url: str,
) -> None:
    http.check_cdn_url(url)
    assert urllib3.util.parse_url(url).host == url.split("//")[1].split("/")[0].split(":")[0]


def test_the_matcher_is_exact_for_hosts_and_by_label_for_suffixes() -> None:
    assert http.in_family("a.b.fbcdn.net", FAMILY) and http.in_family("fbcdn.net", FAMILY)
    assert not http.in_family("afbcdn.net", FAMILY) and not http.in_family("fbcdn.net.x", FAMILY)
    assert http.in_family("h.example", ("h.example",))
    assert not http.in_family("x.h.example", ("h.example",))
    assert not http.in_family("xn--a.fbcdn.net", FAMILY) and not http.in_family("", FAMILY)


def test_an_empty_list_turns_the_cdn_off(settings: Any) -> None:
    settings.META_CDN_HOSTS = ()
    with pytest.raises(http.BlockedDestination):
        http.check_cdn_url(URL)
    with pytest.raises(ValueError, match="META_CDN_HOSTS"):
        http.download(URL, io.BytesIO(), max_bytes=10, hosts=())


@pytest.mark.parametrize(
    "headers",
    [{"Authorization": "Bearer EAAX"}, {"authorization": "x"}, {"X-Any": "1"}, {"Cookie": "a"}],
)
def test_a_cdn_download_takes_no_caller_header_so_no_token_ever_reaches_the_cdn(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]
) -> None:
    manager = serve(monkeypatch, b"ok")
    with pytest.raises(ValueError, match="cabeceras"):
        http.download(URL, io.BytesIO(), max_bytes=10, hosts=FAMILY, headers=headers)
    assert manager.calls == []


def test_a_cdn_download_sends_only_identity_and_is_one_get_without_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, sink = serve(monkeypatch, b"bytes"), io.BytesIO()
    assert http.download(URL, sink, max_bytes=10, hosts=list(FAMILY), headers={}) == 200
    ((args, kwargs),) = manager.calls
    assert args == ("GET", URL) and kwargs["headers"] == {"accept-encoding": "identity"}
    assert kwargs["redirect"] is False and kwargs["retries"].total == 0
    assert sink.getvalue() == b"bytes"


@pytest.mark.parametrize("hosts", [(*FAMILY, "lookaside.fbsbx.com"), ("x.fbcdn.net",), ("a.b",)])
def test_a_mix_or_a_part_of_the_lists_is_not_a_download_mode(
    monkeypatch: pytest.MonkeyPatch, hosts: tuple[str, ...]
) -> None:
    manager = serve(monkeypatch, b"ok")
    with pytest.raises(ValueError, match="META_MEDIA_HOSTS o META_CDN_HOSTS"):
        http.download(URL, io.BytesIO(), max_bytes=10, hosts=hosts)
    assert manager.calls == []


def test_the_cdn_mode_checks_the_url_and_takes_only_the_whole_list(
    monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    manager = serve(monkeypatch, b"ok")
    with pytest.raises(http.BlockedDestination):
        http.download("https://evilfbcdn.net/a", io.BytesIO(), max_bytes=10, hosts=FAMILY)
    settings.META_CDN_HOSTS = (*FAMILY, "h.example")
    with pytest.raises(ValueError, match="META_CDN_HOSTS"):
        http.download(URL, io.BytesIO(), max_bytes=10, hosts=FAMILY)
    assert manager.calls == []


def chain(error: BaseException | None) -> str:
    found = []
    while error is not None:
        found += [str(error), repr(error), repr(error.args)]
        error = error.__cause__ or error.__context__
    return " ".join(found)


@pytest.mark.parametrize(
    "failure",
    [ProtocolError(f"Connection aborted: {URL}"), OSError(f"boom {URL}"),
     urllib3.exceptions.MaxRetryError(None, URL, OSError(URL))],  # type: ignore[arg-type]
)  # fmt: skip
def test_a_failed_cdn_download_carries_no_url_host_or_query_in_its_whole_chain(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    monkeypatch.setattr(http, "_manager", Manager(failure))
    with pytest.raises(http.HTTPError) as caught:
        http.download(URL, io.BytesIO(), max_bytes=10, hosts=FAMILY)
    text = chain(caught.value)
    assert "SECRETO" not in text and CDN_HOST not in text and "fbcdn" not in text


def test_the_resolver_errors_name_no_host(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: Any, **__: Any) -> Any:
        raise OSError(f"no {CDN_HOST}")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(http.BlockedDestination) as caught:
        http.resolve_public(CDN_HOST, 443)
    assert CDN_HOST not in chain(caught.value)

    def idna(*_: Any, **__: Any) -> Any:  # lo que lanza `getaddrinfo` con una etiqueta de 64
        raise UnicodeError("encoding with 'idna' codec failed", f"{'a' * 64}.{CDN_HOST}")

    monkeypatch.setattr(socket, "getaddrinfo", idna)
    with pytest.raises(http.BlockedDestination) as bad:
        http.resolve_public(CDN_HOST, 443)
    assert "fbcdn" not in chain(bad.value)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("10.0.0.1", 443))])
    with pytest.raises(http.NonPublicAddress) as private:
        http.resolve_public(CDN_HOST, 443)
    assert CDN_HOST not in chain(private.value)


@pytest.mark.parametrize(
    ("value", "token_hosts"),
    [("*.fbcdn.net", []), (".net", []), ("lookaside.fbsbx.com", []), (".FBCDN.NET", []),
     ("fbcdn.net", []), (".fbcdn.net,evil.com", []), (".fbcdn.net", ["static.xx.fbcdn.net"]),
     (".fbcdn.net", ["FBCDN.net"])],
)  # fmt: skip
def test_the_cdn_list_is_a_subset_of_the_adr_families_and_never_covers_a_token_host(
    monkeypatch: pytest.MonkeyPatch, value: str, token_hosts: list[str]
) -> None:
    monkeypatch.setenv("META_CDN_HOSTS", value)
    with pytest.raises(ImproperlyConfigured, match="META_CDN_HOSTS"):
        env.cdn_hosts("META_CDN_HOSTS", FAMILY, token_hosts)


def test_the_cdn_list_is_off_by_default_and_takes_the_family(monkeypatch: Any) -> None:
    token = ["graph.facebook.com", "lookaside.fbsbx.com"]
    assert env.cdn_hosts("NO_SUCH_VARIABLE", FAMILY, token) == ()
    monkeypatch.setenv("META_CDN_HOSTS", " .fbcdn.net ")
    assert env.cdn_hosts("META_CDN_HOSTS", FAMILY, token) == FAMILY
