"""The gateway's HTTP layer: parse, call ``app.handle``, serialise. Nothing else lives here."""

import contextlib
import json
import sys
import traceback
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from clausewall.gateway.app import (
    INTERNAL_ERROR,
    handle,
    healthz,
    record_refusals,
    refuse_malformed,
)
from clausewall.gateway.pipeline import Deps, Reply, Request
from clausewall.signed_link import read_exactly

MAX_BODY_BYTES = 64 * 1024
MAX_LENGTH_DIGITS = 7  # of a Content-Length; int() refuses thousands of digits with an exception
SOCKET_TIMEOUT_SECONDS = 30


class GatewayHandler(BaseHTTPRequestHandler):
    deps: Deps  # set by make_server on a per-server subclass
    timeout = SOCKET_TIMEOUT_SECONDS  # a client that stalls cannot hold a thread forever
    server_version = "clausewall"
    sys_version = ""
    raw_requestline: bytes  # set by the standard library before anything is parsed

    def log_message(self, *args: object) -> None:
        return  # the audit log is the record; no request lines on stderr

    def _send(self, reply: Reply) -> None:
        raw = json.dumps(reply.body).encode()
        with contextlib.suppress(OSError):  # the client left; its request is already on record
            self.send_response(reply.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for name, value in reply.headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(raw)

    def _headers(self) -> dict[str, tuple[str, ...]]:
        names = {name.lower() for name in self.headers}
        return {name: tuple(self.headers.get_all(name) or ()) for name in names}

    def _body(self) -> bytes | None:
        """Exactly the bytes one ``Content-Length`` announces, or None: no such header, more than
        one, too large (never read), or a client that stops or stalls before the end."""
        sent = self.headers.get_all("Content-Length") or []
        length = sent[0] if len(sent) == 1 else ""
        if not length.isascii() or not length.isdigit() or len(length) > MAX_LENGTH_DIGITS:
            return None
        if int(length) > MAX_BODY_BYTES:
            return None
        return read_exactly(self, int(length), self.timeout)

    def do_GET(self) -> None:
        self._send(
            healthz(self.deps) if self.path == "/healthz" else Reply(404, {"error": "not_found"})
        )

    def do_POST(self) -> None:
        self._answer(lambda: handle(self.deps, Request(self.path, self._headers(), self._body())))

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Called by the standard library for a request it cannot parse: a POST among them is
        answered on the record like any other."""
        if self.raw_requestline.split(None, 1)[:1] == [b"POST"]:
            self.request_version = self.protocol_version  # so the reply has a status line
            self._answer(lambda: refuse_malformed(self.deps, code))
        else:
            super().send_error(code, message, explain)

    def _answer(self, answer: Callable[[], Reply]) -> None:
        try:
            reply = answer()
        except Exception:  # never crash the thread, never echo internals to the client
            traceback.print_exc(file=sys.stderr)
            reply = INTERNAL_ERROR
        self._send(reply)


class GatewayServer(ThreadingHTTPServer):
    """Also puts the refusals of ended rate-limit windows on record, twice a second (the poll
    interval of ``serve_forever``) and when it closes."""

    deps: Deps  # set by make_server on a per-server subclass

    def service_actions(self) -> None:
        super().service_actions()
        record_refusals(self.deps)

    def server_close(self) -> None:
        super().server_close()
        record_refusals(self.deps, everything=True)


def make_server(host: str, port: int, deps: Deps) -> ThreadingHTTPServer:
    handler = type("ClausewallHandler", (GatewayHandler,), {"deps": deps})
    server = type("ClausewallServer", (GatewayServer,), {"deps": deps})
    made: ThreadingHTTPServer = server((host, port), handler)
    return made
