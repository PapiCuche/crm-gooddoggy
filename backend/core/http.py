"""HTTP saliente anti-SSRF (B9): allowlist https, IP pública validada al conectar y fijada, sin
redirects ni proxies. Único módulo con urllib3. Diseño: docs/architecture/storage-http.md. Única
excepción (ADR-041): en el stack local, Graph va al simulador (`_simulated`). F8-13d: `before_send`,
una comprobación del llamador ya conectado y antes de escribir nada (solo puede negar el envío)."""

import contextvars
import io
import ipaddress
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import IO, Any
from urllib.parse import urlsplit

import urllib3
from django.conf import settings
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

HTTPError = urllib3.exceptions.HTTPError  # lo que lanza una petición que no llegó a respuesta
MAX_RESPONSE = 1 << 20  # una respuesta mayor no es de un servicio de la allowlist: se corta
DOWNLOAD_SECONDS = 90.0  # plazo total de una descarga (ver `download`: qué cubre y qué no)
CHUNK = 64 * 1024
LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")  # una etiqueta de la CDN (MEDIA-04a)
HOST_MAX = 253
CDN_URL_MAX = 2048  # MEDIA-04a: la URL de un adjunto de Instagram o Messenger (ADR-054 §3)
# Cabeceras que el llamador no puede poner: las del destino (sale de la URL) y las de enmarcado.
FORBIDDEN_HEADERS = frozenset({"host", "transfer-encoding", "content-length", "connection"})


class ResponseTooLarge(HTTPError):
    """La respuesta pasó `MAX_RESPONSE`: se deja de leer (la petición ya se envió)."""


class DownloadTooSlow(HTTPError):
    """Una descarga pasó su plazo total (un servidor que gotea para no acabar)."""


class UnsupportedEncoding(HTTPError):
    """La descarga trae un `Content-Encoding`: no se decodifica nunca (una bomba gzip)."""


class DownloadFailed(HTTPError):
    """La red falló durante una descarga. Sin el texto del error original: lleva la URL firmada."""


class BlockedDestination(Exception):  # noqa: N818 — resultado de política, no un fallo de red
    """Destino fuera de la allowlist o que resuelve a una IP no pública."""


class NonPublicAddress(BlockedDestination):
    """El DNS contestó con una IP no pública (p. ej., rebinding): no se conecta. Un DNS que no
    contesta es `BlockedDestination` a secas (pasajero)."""


# Prefijos que llevan una IPv4 incrustada (NAT64, compatibles, SIIT) o no enrutables en Internet.
_BLOCKED = [ipaddress.ip_network(n) for n in (
    "64:ff9b::/96", "64:ff9b:1::/48", "::/96", "::ffff:0:0:0/96", "fec0::/10", "192.88.99.0/24",
)]  # fmt: skip


def is_public(ip: str) -> bool:
    address = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(address, ipaddress.IPv6Address):
        embedded = address.ipv4_mapped or address.sixtofour or (address.teredo or (None, None))[1]
        if embedded is not None and not is_public(str(embedded)):
            return False
    if any(address in network for network in _BLOCKED if network.version == address.version):
        return False
    return address.is_global and not address.is_multicast


def resolve_public(host: str, port: int) -> str:
    """Una IP pública de `host` que este equipo puede alcanzar (F7b-12). `AI_ADDRCONFIG` deja
    fuera las familias sin dirección configurada (un servidor solo IPv4 no recibe AAAA) y, entre
    las que quedan, gana IPv4: ordenar el texto ponía `2a03:…` antes que `57.…` y fijaba una IPv6
    inalcanzable. Todas las direcciones devueltas pasan el control de IP pública."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_ADDRCONFIG)
    except OSError, UnicodeError:  # `idna` lanza `UnicodeError` con el host entero
        infos = None
    if infos is None:  # fuera del `except`: el error del DNS (con el host) no va de contexto
        raise BlockedDestination("No se pudo resolver el destino")
    ips = {str(info[4][0]) for info in infos}
    if not ips:
        raise BlockedDestination("El destino no tiene direcciones")
    if any("%" in ip for ip in ips) or not all(is_public(ip) for ip in ips):  # `%`: zona
        raise NonPublicAddress("El destino resuelve a una IP no pública")
    return str(min((ipaddress.ip_address(ip) for ip in ips), key=lambda a: (a.version, a)))


class _Watchdog:
    """Corta los sockets de una descarga al vencer su plazo total: los tiempos de urllib3 son por
    lectura y un servidor que gotea (apretón TLS, cabeceras o cuerpo) los reiniciaría sin fin.
    `watch` guarda un **duplicado** del socket (`ssl` suelta el descriptor original al empezar el
    apretón). El duplicado mantiene vivo ese socket, aunque la descarga ya cerrara el suyo, hasta
    que `stop` lo cierra y deja inerte al temporizador bajo el cerrojo: nunca corta uno ajeno."""

    def __init__(self, seconds: float) -> None:
        self.fired, self._stopped, self._sockets = False, False, []  # type: ignore[var-annotated]
        self._lock = threading.Lock()
        self._timer = threading.Timer(max(seconds, 0.0), self._fire)
        self._timer.daemon = True

    def start(self) -> None:
        self._timer.start()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            self._timer.cancel()
            sockets, self._sockets = self._sockets, []
        for sock in sockets:
            sock.close()

    def watch(self, sock: socket.socket) -> None:
        with self._lock:
            if self._stopped:
                return
            self._sockets.append(socket.socket.dup(sock))
            if self.fired:
                self._shutdown()

    def _fire(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self.fired = True
            self._shutdown()

    def _shutdown(self) -> None:
        for sock in self._sockets:
            try:  # el de la clase base: `SSLSocket.shutdown` cambia estado desde otro hilo
                socket.socket.shutdown(sock, socket.SHUT_RDWR)
            except OSError:
                pass  # ya cerrado


_watchdog: contextvars.ContextVar[_Watchdog | None] = contextvars.ContextVar(
    "http_watchdog", default=None
)


def _watch(sock: socket.socket) -> None:
    if (dog := _watchdog.get()) is not None:
        dog.watch(sock)


class Withheld(Exception):  # noqa: N818 — la negativa del llamador, no un fallo de red
    """`before_send` no dio `True` o falló: la conexión se abrió, pero no se escribió nada. No es
    `HTTPError` ni `OSError`: urllib3 no la reintenta."""


_before_send: contextvars.ContextVar[Callable[[], bool] | None] = contextvars.ContextVar(
    "http_before_send", default=None
)


def _checked(conn: HTTPConnection) -> None:
    """F8-13d: con la conexión abierta (TCP y TLS; la de http se abre aquí) y antes de la primera
    línea de la petición, `before_send()`; en cada intento, también en una conexión reusada. Otra
    cosa que `True`, o un error (sin su mensaje), es `Withheld`: no sale nada."""
    if (check := _before_send.get()) is None:
        return
    if conn.sock is None:
        conn.connect()
    try:
        passed = check() is True
    except Exception:
        passed = False
    if not passed:
        raise Withheld from None


class _CheckedHTTPConnection(HTTPConnection):  # la del simulador local (ADR-041)
    def request(self, *args: Any, **kwargs: Any) -> None:
        _checked(self)
        super().request(*args, **kwargs)


class _SimulatorPool(HTTPConnectionPool):
    ConnectionCls = _CheckedHTTPConnection


class _GuardedHTTPSConnection(HTTPSConnection):
    def request(self, *args: Any, **kwargs: Any) -> None:
        _checked(self)
        super().request(*args, **kwargs)

    def _new_conn(self) -> socket.socket:
        name = self._dns_host  # en urllib3, `host` (SNI, certificado, Host:) deriva de _dns_host
        self._dns_host = resolve_public(name, self.port)
        try:
            sock = super()._new_conn()  # conecta a la IP validada
        finally:
            self._dns_host = name  # TLS y la cabecera Host siguen usando el nombre
        try:
            _watch(sock)  # antes del apretón TLS: es el socket del núcleo de toda la conexión
        except BaseException:
            sock.close()
            raise
        return sock


class _GuardedPool(HTTPSConnectionPool):
    ConnectionCls = _GuardedHTTPSConnection

    def _put_conn(self, conn: Any) -> None:
        if conn is not None and _watchdog.get() is not None:  # la de una descarga nunca se reusa:
            conn.close()  # la siguiente abriría sin `_new_conn` (sin vigilante) y sin su plazo
            conn = None
        super()._put_conn(conn)


_LIMITS: dict[str, Any] = {
    "timeout": urllib3.Timeout(connect=5.0, read=15.0),
    # `other=0`: urllib3 repite un POST ante un error TLS «de otro tipo» (`SSLError`) aunque la
    # petición ya se enviara y el fallo llegara al leer la respuesta: un envío duplicado.
    "retries": urllib3.Retry(total=2, redirect=False, raise_on_redirect=False, other=0),
}
_manager = urllib3.PoolManager(**_LIMITS)
_manager.pool_classes_by_scheme = {"https": _GuardedPool}
# ADR-041: el gestor del simulador local de Graph: solo http, con los mismos tiempos y reintentos.
_simulator = urllib3.PoolManager(**_LIMITS)
_simulator.pool_classes_by_scheme = {"http": _SimulatorPool}


def _simulated(url: str) -> str | None:
    """ADR-041: solo con `DEBUG` y `META_GRAPH_SIMULATOR_URL` (que solo los settings `local` leen;
    production, migrate y test no arrancan con ella), una URL de Graph que ya pasó `check_url` va
    al simulador con la misma ruta y consulta. Cualquier otro destino: `None`, la política de
    siempre (https, 443, allowlist, IP pública)."""
    origin = settings.META_GRAPH_SIMULATOR_URL
    parts = urlsplit(url)
    if not (settings.DEBUG and origin) or parts.hostname != settings.META_GRAPH_HOST:
        return None
    return origin + parts.path + (f"?{parts.query}" if parts.query else "")


def never_connected(error: BaseException) -> bool:
    """¿El fallo ocurrió antes de enviar la petición (no se pudo conectar, la IP no era pública,
    TLS falló)? Entonces el servidor no recibió nada y repetirla es seguro; cualquier otro fallo
    (tiempo de lectura agotado, conexión cortada) es ambiguo: la petición pudo llegar."""
    if isinstance(error, urllib3.exceptions.MaxRetryError):
        error = error.reason or error
    if isinstance(error, urllib3.exceptions.SSLError):
        # Un error TLS también puede llegar al leer la respuesta, con la petición ya enviada: solo
        # un certificado que no vale (apretón de manos) es seguro; cualquier otro es ambiguo.
        inner = error.args[0] if error.args else None
        return isinstance(inner, ssl.SSLCertVerificationError)
    connect = (
        BlockedDestination, Withheld, urllib3.exceptions.ConnectTimeoutError,
        urllib3.exceptions.NewConnectionError,
    )  # fmt: skip
    return isinstance(error, connect)


def in_family(host: str, entries: Iterable[str]) -> bool:
    """D-MEDIA-10 (ADR-054 §3): una entrada `.sufijo` casa solo en límite de etiqueta (`host` es el
    sufijo sin el punto o termina en `.sufijo`); otra, solo el host exacto. Cada etiqueta, no vacía
    y de 1 a 63 de `[a-z0-9-]` sin `-` en los extremos; el host, hasta 253; sin IDN (`xn--`)."""
    labels = host.split(".")
    if "xn--" in host or len(host) > HOST_MAX or not all(LABEL.fullmatch(x) for x in labels):
        return False
    return any(
        host == entry or (entry.startswith(".") and (host == entry[1:] or host.endswith(entry)))
        for entry in entries
    )


def check_cdn_url(url: str) -> None:
    """La URL de un adjunto de Instagram o Messenger (MEDIA-04a): lo de `check_url` con la familia
    de `META_CDN_HOSTS`, y además acotada, sin fragmento y con el host ya en minúsculas."""
    if len(url) > CDN_URL_MAX or "#" in url:
        raise BlockedDestination("URL de la CDN no válida")
    check_url(url, settings.META_CDN_HOSTS, family=True)
    parts = urlsplit(url)
    if parts.netloc not in (parts.hostname, f"{parts.hostname}:443"):
        raise BlockedDestination("URL de la CDN no válida")


def check_url(url: str, hosts: Iterable[str] | None = None, *, family: bool = False) -> None:
    """https, puerto 443, sin credenciales y un host de `hosts` (por omisión, la allowlist; con
    `family`, por familia: `in_family`). La URL se lee con dos analizadores (el de Python y el de
    urllib3, que es el que conecta): si discrepan en el esquema, el host o el puerto, o trae
    controles, espacios o `\\`, se rechaza. El error nunca lleva la URL ni el host."""
    if not url.isascii() or any(c <= " " or c in "\\\x7f" for c in url):
        raise BlockedDestination("URL con caracteres no válidos")
    try:
        parts = urlsplit(url)
        port = parts.port
        seen = urllib3.util.parse_url(url)
        bad = False
    except ValueError:  # un puerto fuera de rango o no numérico, un corchete suelto
        bad = True  # se lanza fuera del `except`: el error de urllib3 lleva la URL entera
    if bad:
        raise BlockedDestination("URL no válida") from None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username or parts.password:
        raise BlockedDestination("Solo https y sin credenciales en la URL")
    allowed = {h.lower() for h in (settings.HTTP_ALLOWED_HOSTS if hosts is None else hosts)}
    if not (in_family(host, allowed) if family else host in allowed):
        raise BlockedDestination("Host fuera de la allowlist")
    if port not in (None, 443):
        raise BlockedDestination("Solo el puerto 443")
    if (seen.scheme, (seen.host or "").lower(), seen.port) != ("https", host, port):
        raise BlockedDestination("La URL se lee distinto según el analizador")


def _check_headers(headers: dict[str, str] | None) -> dict[str, str]:
    """Las cabeceras del llamador con el nombre en minúsculas; sin `FORBIDDEN_HEADERS`."""
    named = {name.lower(): value for name, value in (headers or {}).items()}
    if FORBIDDEN_HEADERS & named.keys():
        raise BlockedDestination("Cabecera que el llamador no puede poner")  # TLS/Host = URL
    if any(c < " " and c != "\t" or c == "\x7f" for value in named.values() for c in value):
        raise BlockedDestination("Valor de cabecera con controles")  # sin el valor: es el token
    return named


NO_RETRY = urllib3.Retry(total=0, redirect=False, raise_on_redirect=False)
MAX_READ_SECONDS = 120.0


def request(
    method: str, url: str, *, headers: dict[str, str] | None = None, body: bytes | None = None,
    json: Any = None, retry: bool = True, read_seconds: float | None = None,
    before_send: Callable[[], bool] | None = None,
) -> urllib3.BaseHTTPResponse:  # fmt: skip
    """Sin `**kwargs`: no se pueden quitar timeouts ni el bloqueo de redirects. `retry=False` solo
    **quita** los reintentos (y la espera de `Retry-After`): para quien no puede esperar, como una
    prueba dentro de una petición web (F8-03b). `read_seconds` alarga la espera de lectura (un
    modelo de IA responde en segundos, F8-05), como mucho hasta `MAX_READ_SECONDS`. `before_send`
    (F8-13d): ver `_checked`; no quita ninguna comprobación, solo puede negar el envío."""
    check_url(url)
    _check_headers(headers)  # los nombres originales se envían tal cual: ya no hay prohibidos
    extra: dict[str, Any] = {} if retry else {"retries": NO_RETRY}
    if read_seconds is not None:
        read = min(max(read_seconds, 1.0), MAX_READ_SECONDS)
        extra["timeout"] = urllib3.Timeout(connect=5.0, read=read)
    target = _simulated(url)  # después de `check_url`: la URL de Graph cumple la política
    token = _before_send.set(before_send)
    try:
        reply = (_simulator if target else _manager).request(
            method, target or url, headers=headers, body=body, json=json, redirect=False,
            preload_content=False, **extra,
        )  # fmt: skip
    finally:
        _before_send.reset(token)
    data = reply.read(MAX_RESPONSE + 1)  # nunca más de `MAX_RESPONSE` + 1 bytes en memoria
    reply.release_conn()
    if len(data) > MAX_RESPONSE:
        raise ResponseTooLarge
    # `data` ya viene decodificado: sin estas cabeceras urllib3 lo decodificaría (o lo mediría) otra
    # vez y una respuesta con `Content-Encoding: gzip` fallaría con `DecodeError`.
    skip = {"content-encoding", "content-length", "transfer-encoding"}
    headers = {k: v for k, v in reply.headers.items() if k.lower() not in skip}
    return urllib3.HTTPResponse(
        body=io.BytesIO(data), headers=headers, status=reply.status, preload_content=True
    )


def form(fields: dict[str, Any]) -> tuple[bytes, str]:
    """Un cuerpo `multipart/form-data` y su `Content-Type` (con el separador) para `request`."""
    body, kind = urllib3.encode_multipart_formdata(fields)
    return body, kind


def download(
    url: str, sink: IO[bytes], *, max_bytes: int, hosts: Iterable[str],
    headers: dict[str, str] | None = None, seconds: float = DOWNLOAD_SECONDS,
) -> int:  # fmt: skip
    """GET en flujo hacia `sink` (F7-09a1a): el mismo `_manager` que `request` (https, 443, IP
    pública fijada, sin redirecciones), con `hosts` en lugar de la allowlist. `hosts` tiene que ser
    un subconjunto de `META_MEDIA_HOSTS` (se envía `headers`, el token, a todos: `ValueError`) o,
    MEDIA-04a, exactamente `META_CDN_HOSTS` (`check_cdn_url`): entonces ninguna cabecera del
    llamador (`ValueError`), nunca un token a la CDN (ADR-054 §9).
    Sin reintentos ni decodificación (un `Content-Encoding` es `UnsupportedEncoding`). Al `sink`
    nunca llega más de `max_bytes` (`ResponseTooLarge`). Plazo (`DownloadTooSlow`): antes de cada
    lectura (`read1`) y con un vigilante que corta el socket, también en el apretón TLS y las
    cabeceras; no cubre `getaddrinfo`. Un fallo de red es `DownloadFailed`, sin el texto original
    (la URL firmada) ni como causa ni como contexto; un fallo del `sink` es un `OSError` tal cual.
    Solo con 200 se escribe en `sink`; ante **cualquier** excepción, el llamador lo descarta."""
    wanted, cdn = {h.lower() for h in hosts}, {h.lower() for h in settings.META_CDN_HOSTS}
    if cdn and wanted == cdn:
        if headers:
            raise ValueError("Una descarga de la CDN no lleva cabeceras del llamador")
        check_cdn_url(url)
    elif wanted and wanted <= {h.lower() for h in settings.META_MEDIA_HOSTS}:
        check_url(url, wanted)
    else:
        raise ValueError("Los hosts de una descarga: META_MEDIA_HOSTS o META_CDN_HOSTS")
    sent = _check_headers(headers) | {"accept-encoding": "identity"}
    with deadline(seconds) as dog:
        return _fetch(url, sink, max_bytes, sent, seconds, dog)


@contextmanager
def deadline(seconds: float) -> Iterator[_Watchdog]:
    """Un plazo total para las conexiones que el bloque abre (F7-09b2: la subida a Meta): el
    vigilante las corta al vencer (`fired`) y no vuelven a la reserva. No cubre `getaddrinfo` ni una
    conexión que ya estaba en la reserva (deuda en #734); el corte llega como error de red."""
    dog = _Watchdog(seconds)
    token = _watchdog.set(dog)
    try:
        dog.start()
        yield dog
    finally:
        dog.stop()
        _watchdog.reset(token)


def _fetch(
    url: str, sink: IO[bytes], max_bytes: int, headers: dict[str, str], seconds: float,
    dog: _Watchdog,
) -> int:  # fmt: skip
    deadline = time.monotonic() + seconds
    lapse = urllib3.Timeout(connect=min(5.0, seconds), read=min(15.0, seconds))
    never = urllib3.Retry(total=0, redirect=False, raise_on_redirect=False)
    reply, failed = None, False
    try:
        reply = _manager.request(
            "GET", url, headers=headers, redirect=False, preload_content=False, retries=never,
            timeout=lapse,
        )  # fmt: skip
    except HTTPError, OSError:
        failed = True
    if reply is None:  # fuera del `except`: sin la excepción de urllib3 (lleva la URL) de contexto
        raise (DownloadTooSlow if dog.fired else DownloadFailed) from None
    try:
        if reply.status != 200:
            return int(reply.status)
        if reply.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
            raise UnsupportedEncoding
        declared = reply.headers.get("Content-Length", "")
        if re.fullmatch(r"[0-9]{1,18}", declared) and int(declared) > max_bytes:
            raise ResponseTooLarge
        total = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or dog.fired:
                raise DownloadTooSlow
            try:
                if (sock := getattr(reply.connection, "sock", None)) is not None:
                    sock.settimeout(min(15.0, remaining))  # cada `recv`, como mucho lo que queda
                chunk = reply.read1(CHUNK, decode_content=False)
            except HTTPError, OSError:
                failed = True
                break
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ResponseTooLarge
            view = memoryview(chunk)
            while view:  # un `write` parcial no pierde bytes; un error del sink sale tal cual
                written = sink.write(view)
                if not written:  # `None` o 0: sin avance no hay fin (nunca un giro infinito)
                    raise OSError("el destino no acepta más bytes")
                view = view[written:]
        # un corte del vigilante llega como fin de cuerpo (en uno sin `Content-Length`): no es 200
        if failed or dog.fired:
            raise (DownloadTooSlow if dog.fired else DownloadFailed) from None
        return 200
    finally:
        reply.close()  # la conexión nunca vuelve a la reserva (`_GuardedPool._put_conn`)
