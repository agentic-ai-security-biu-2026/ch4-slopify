"""Each environment's own probe, on its own port, apart from the tool API: what the environment is
really doing, not what the platform's tools say about it (docs/CONTRACTS.md section 12).

``GET /probe/<environment>`` -> ``{"environment", "status", "config_sha256"}``, the hash of the
config it runs now (null when it has none). Only the checker asks (``clausewall.checker``)."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from clausewall.canonical import sha256_json
from slopify.server import Store

PREFIX = "/probe/"


def reading(store: Store, env_id: str) -> dict[str, object] | None:
    env = store.snapshot().environments.get(env_id)
    if env is None:
        return None
    config = None if env.config is None else sha256_json(env.config)
    return {"environment": env_id, "status": env.status, "config_sha256": config}


class ProbeHandler(BaseHTTPRequestHandler):
    store: Store  # set by make_probe_server on a per-server subclass

    def log_message(self, *args: object) -> None:
        return

    def do_GET(self) -> None:
        found = None
        if self.path.startswith(PREFIX):
            found = reading(self.store, self.path.removeprefix(PREFIX))
        raw = json.dumps({"error": "not_found"} if found is None else found).encode()
        self.send_response(404 if found is None else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def make_probe_server(host: str, port: int, store: Store) -> ThreadingHTTPServer:
    handler = type("SlopifyProbeHandler", (ProbeHandler,), {"store": store})
    return ThreadingHTTPServer((host, port), handler)
