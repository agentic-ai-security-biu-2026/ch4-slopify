"""The gateway's HTTP layer: parse, call ``app.handle``, serialise. Nothing else lives here."""

import json
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from clausewall.gateway.app import handle, healthz
from clausewall.gateway.pipeline import Deps, Reply, Request

MAX_BODY_BYTES = 64 * 1024
SOCKET_TIMEOUT_SECONDS = 30
INTERNAL_ERROR = Reply(500, {"ok": False, "error": "internal_error"})


class GatewayHandler(BaseHTTPRequestHandler):
    deps: Deps  # set by make_server on a per-server subclass
    timeout = SOCKET_TIMEOUT_SECONDS  # a client that stalls cannot hold a thread forever
    server_version = "clausewall"
    sys_version = ""

    def log_message(self, *args: object) -> None:
        return  # the audit log is the record; no request lines on stderr

    def _send(self, reply: Reply) -> None:
        raw = json.dumps(reply.body).encode()
        self.send_response(reply.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _headers(self) -> dict[str, tuple[str, ...]]:
        names = {name.lower() for name in self.headers}
        return {name: tuple(self.headers.get_all(name) or ()) for name in names}

    def _body(self) -> bytes | None:
        """The body, or None when it is absurdly large (never read; the reply is bad_json)."""
        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdigit():
            return b""
        if int(length) > MAX_BODY_BYTES:
            return None
        return self.rfile.read(int(length))

    def do_GET(self) -> None:
        self._send(
            healthz(self.deps) if self.path == "/healthz" else Reply(404, {"error": "not_found"})
        )

    def do_POST(self) -> None:
        try:
            reply = handle(self.deps, Request(self.path, self._headers(), self._body()))
        except Exception:  # never crash the thread, never echo internals to the client
            traceback.print_exc(file=sys.stderr)
            reply = INTERNAL_ERROR
        self._send(reply)


def make_server(host: str, port: int, deps: Deps) -> ThreadingHTTPServer:
    handler = type("ClausewallHandler", (GatewayHandler,), {"deps": deps})
    return ThreadingHTTPServer((host, port), handler)
