"""Slopify HTTP layer (docs/CONTRACTS.md section 12): plain ``http.server``, no auth by design."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from clausewall.catalog import Catalog
from slopify.state import State, state_to_json
from slopify.tools import Result, ToolError, call_tool

# Gateway-only endpoints answered as no-ops so the agent runs unchanged without the gateway.
BASELINE_STUBS: dict[str, dict[str, object]] = {
    "/sessions": {"ok": True, "session_id": "unprotected"},
    "/approvals": {"ok": True, "decision": "allow"},
    "/elevations": {"ok": True, "decision": "allow"},
    "/pending": {"ok": True, "decision": "allow", "requests": []},  # nothing is ever held
    "/demo/clock": {"ok": True},
}


class Store:
    """The current state behind a lock; each call swaps in the next frozen state."""

    def __init__(self, catalog: Catalog, initial: State) -> None:
        self._catalog = catalog
        self._initial = initial
        self._state = initial
        self._lock = threading.Lock()

    def snapshot(self) -> State:
        with self._lock:
            return self._state

    def call(self, tool: object, args: object) -> Result:
        with self._lock:
            self._state, result = call_tool(self._state, self._catalog, tool, args)
            return result

    def reset(self) -> None:
        with self._lock:
            self._state = self._initial


class _BadJsonError(ValueError):
    pass


class Handler(BaseHTTPRequestHandler):
    store: Store  # set by make_server on a per-server subclass

    def log_message(self, *args: object) -> None:
        return

    def _send(self, status: int, body: dict[str, object]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_object(self) -> dict[str, object]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0:
                raise ValueError("negative Content-Length")
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (ValueError, RecursionError) as exc:
            raise _BadJsonError from exc
        if not isinstance(payload, dict):
            raise _BadJsonError
        return payload

    def do_GET(self) -> None:
        if self.path == "/healthz":
            return self._send(200, {"ok": True})
        if self.path == "/state":
            return self._send(200, state_to_json(self.store.snapshot()))
        return self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        try:
            payload = self._read_object()
        except _BadJsonError:
            return self._send(400, {"ok": False, "error": "bad_json"})
        if self.path == "/tools/call":
            try:
                result = self.store.call(payload.get("tool"), payload.get("args"))
            except ToolError as err:
                return self._send(err.status, {"ok": False, "error": err.code})
            return self._send(200, {"ok": True, "result": result})
        if self.path == "/reset":
            self.store.reset()
            return self._send(200, {"ok": True})
        if self.path in BASELINE_STUBS:
            return self._send(200, BASELINE_STUBS[self.path])
        return self._send(404, {"error": "not_found"})


def make_server(host: str, port: int, store: Store) -> ThreadingHTTPServer:
    handler = type("SlopifyHandler", (Handler,), {"store": store})
    return ThreadingHTTPServer((host, port), handler)
