"""The witness over HTTP (stdlib). Four calls, none of which deletes or resets anything:

- ``GET /healthz``
- ``GET /latest?log_id=&nonce=``: the newest checkpoint, signed now
- ``GET /export?log_id=&nonce=``: every record of the log, to keep as a file
- ``POST /checkpoint`` ``{"checkpoint", "signature"}``: 200 and the receipt, 400 malformed,
  403 unknown log or wrong gateway key, 409 ``gap`` / ``backwards`` / ``fork``, 500 not stored

Which logs exist, and the gateway key of each, is the witness's own configuration: a gateway
cannot enrol a new log id to leave its history behind."""

import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from clausewall.bounded_http import BoundedServer
from clausewall.signed_link import (
    Answer,
    JsonHandler,
    is_nonce,
    refusal,
    serve_json,
    signature_problem,
)

from .protocol import RefusedError, is_checkpoint
from .store import StoreError, WitnessStore


@dataclass(frozen=True)
class Witness:
    store: WitnessStore
    logs: Mapping[str, bytes]  # log id -> that gateway's raw public key


def submit(witness: Witness, raw: bytes) -> Answer:
    """``POST /checkpoint``."""
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return refusal(400, "malformed", "not JSON")
    payload = body.get("checkpoint") if isinstance(body, dict) else None
    if not isinstance(payload, dict) or not is_checkpoint(payload):
        return refusal(400, "malformed", "not a checkpoint of this version")
    log_id = str(payload["log_id"])
    public = witness.logs.get(log_id)
    if public is None:
        return refusal(403, "unknown_log", "this witness is not configured for that log id")
    if signature_problem(public, "gateway", payload, body.get("signature")) is not None:
        return refusal(403, "bad_signature", "not signed with the key pinned for this log")
    try:
        return 200, witness.store.accept(log_id, payload)
    except RefusedError as exc:
        return refusal(400 if exc.code == "malformed" else 409, exc.code, str(exc))


def read(witness: Witness, target: str) -> Answer:
    """``GET``: the health check, the newest checkpoint or the export."""
    parts = urlsplit(target)
    if parts.path == "/healthz":
        return 200, b'{"ok":true}\n'
    if parts.path not in ("/latest", "/export"):
        return refusal(404, "not_found")
    query = parse_qs(parts.query)
    log_id, nonce = query.get("log_id", [""])[0], query.get("nonce", [""])[0]
    if log_id not in witness.logs:
        return refusal(403, "unknown_log", "this witness is not configured for that log id")
    if not is_nonce(nonce):
        return refusal(400, "malformed", "nonce must be 16 to 64 letters and digits")
    call = witness.store.latest if parts.path == "/latest" else witness.store.export
    return 200, call(log_id, nonce)


class WitnessHandler(JsonHandler):
    witness: Witness  # set by make_server on a per-server subclass

    def do_GET(self) -> None:  # noqa: N802
        try:
            answer = read(self.witness, self.path)
        except StoreError as exc:
            print(f"witness: {exc}", file=sys.stderr, flush=True)
            answer = refusal(500, "store_unavailable")
        self.send_answer(answer)

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/checkpoint":
            return self.send_answer(refusal(404, "not_found"))
        body = self.read_body()
        if body is None:
            return self.send_answer(refusal(400, "malformed", "no usable Content-Length"))
        try:
            answer = submit(self.witness, body)
        except StoreError as exc:
            print(f"witness: {exc}", file=sys.stderr, flush=True)
            answer = refusal(500, "store_unavailable")
        if answer[0] != 200:  # a refusal is what an operator must see
            print(f"witness REFUSED: {answer[1].decode().strip()}", file=sys.stderr, flush=True)
        self.send_answer(answer)


def make_server(host: str, port: int, witness: Witness) -> BoundedServer:
    handler = type("ClausewallWitnessHandler", (WitnessHandler,), {"witness": witness})
    return serve_json(host, port, handler)
