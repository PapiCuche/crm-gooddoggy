"""`FakeGmail` por http para el stack de desarrollo (F12-01; perfil `gmail-sim` del compose). Solo
la biblioteca estándar: el contenedor monta solo esta carpeta. No registra peticiones (llevan
códigos y tokens). Uso: `python -m tests.gmail_sim.server --port 8091`."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from tests.gmail_sim.api import FakeGmail

BODY_MAX = 1 << 20  # un cuerpo mayor, sin longitud o con `chunked` es 413 sin leerlo


def serve(host: str, port: int, simulator: Any) -> ThreadingHTTPServer:
    """`simulator`: un `FakeGmail` u otro objeto con su mismo `handle`."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _serve(self) -> None:
            size = self.headers.get("Content-Length") or "0"
            valid = size.isascii() and size.isdecimal() and len(size) <= 8  # nada de «²» ni «٣»
            if "Transfer-Encoding" in self.headers or not valid or int(size) > BODY_MAX:
                self.close_connection = True
                return self._reply(413, {"Connection": "close"}, b"")
            body = self.rfile.read(int(size)) if int(size) else None
            self._reply(*simulator.handle(self.command, self.path, dict(self.headers), body))

        def _reply(self, status: int, headers: dict[str, str], payload: bytes) -> None:
            self.send_response(status)
            for name, value in {**headers, "Content-Length": str(len(payload))}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = _serve

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Simulador local de Gmail y del OAuth de Google")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8091)
    args = parser.parse_args()
    print(f"gmail-sim en http://{args.host}:{args.port}", flush=True)  # noqa: T201
    serve(args.host, args.port, FakeGmail()).serve_forever()
