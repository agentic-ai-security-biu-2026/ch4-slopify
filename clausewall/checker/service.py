"""The checker over HTTP (stdlib). It keeps no state and changes nothing:

- ``GET /healthz``
- ``POST /attest`` ``{"kind": "safety", "nonce", "config"}`` or
  ``{"kind": "health", "nonce", "environments": [...]}``: 200 and the signed record, 400
  ``malformed``, 502 ``probe_failed`` (nothing is signed about an environment that did not answer)

Anyone who reaches it may ask: an answer is only good for the call whose nonce it carries."""

import json
import re
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from clausewall.bounded_http import BoundedServer
from clausewall.canonical import CanonicalJsonError, sha256_json, utc_text
from clausewall.signed_link import (
    Answer,
    JsonHandler,
    LinkError,
    exchange,
    is_nonce,
    refusal,
    serve_json,
)

from .protocol import (
    HEALTH,
    SAFETY,
    STATUSES,
    HealthResult,
    Probed,
    SafetyResult,
    signed_record,
)
from .rules import SafetyRules

PROBE_TIMEOUT_SECONDS = 1.0  # less than the gateway waits for the whole answer
MAX_ENVIRONMENTS = 64  # probed at the same time
ENVIRONMENT_SLOT = "{environment}"
_ENVIRONMENT = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
Probe = Callable[[str], Probed]  # raises ProbeError


class ProbeError(RuntimeError):
    """The environment gave no usable answer about itself."""


@dataclass(frozen=True)
class Checker:
    key: Ed25519PrivateKey = field(repr=False)
    rules: SafetyRules
    probe: Probe
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)


def http_probe(url: str, timeout: float = PROBE_TIMEOUT_SECONDS) -> Probe:
    """Ask the environment itself: ``GET <url>`` with its id in place of ``{environment}``, which
    answers ``{"environment", "status", "config_sha256"}``."""

    def probe(environment: str) -> Probed:
        try:
            status, raw = exchange("GET", url.replace(ENVIRONMENT_SLOT, environment), None, timeout)
            body = json.loads(raw)
        except (LinkError, ValueError, RecursionError) as exc:
            raise ProbeError(type(exc).__name__) from exc
        if status != 200 or not isinstance(body, dict) or body.get("environment") != environment:
            raise ProbeError("not an answer about this environment")
        said, config = body.get("status"), body.get("config_sha256")
        if said not in STATUSES:
            raise ProbeError("an unknown status")
        if config is not None and not (isinstance(config, str) and _SHA256.fullmatch(config)):
            raise ProbeError("config_sha256 is not a sha256")
        return Probed(said, config)

    return probe


def _safety(checker: Checker, nonce: str, config: object) -> Answer:
    if not isinstance(config, dict):
        return refusal(400, "malformed", "config must be an object")
    try:
        digest = sha256_json(config)
    except (CanonicalJsonError, RecursionError):
        return refusal(400, "malformed", "config is not canonical JSON")
    result = SafetyResult(digest, checker.rules.failures(config), checker.rules.sha256)
    return 200, signed_record(checker.key, result, nonce, utc_text(checker.clock()))


def _try_probe(probe: Probe, environment: str) -> Probed | None:
    try:
        return probe(environment)
    except ProbeError as exc:
        print(f"checker: no reading of {environment}: {exc}", file=sys.stderr, flush=True)
        return None


def _health(checker: Checker, nonce: str, asked: object) -> Answer:
    if not isinstance(asked, list) or not 0 < len(asked) <= MAX_ENVIRONMENTS:
        return refusal(400, "malformed", f"environments must list 1 to {MAX_ENVIRONMENTS} ids")
    if not all(isinstance(env, str) and _ENVIRONMENT.fullmatch(env) for env in asked):
        return refusal(400, "malformed", "environments must be environment ids")
    with ThreadPoolExecutor(max_workers=len(asked)) as pool:
        answers = pool.map(lambda env: _try_probe(checker.probe, env), asked)
        readings = {env: seen for env, seen in zip(asked, answers, strict=True) if seen is not None}
    if not readings:
        return refusal(502, "probe_failed", "no environment asked about answered")
    at = utc_text(checker.clock())
    return 200, signed_record(checker.key, HealthResult(readings), nonce, at)


def attest(checker: Checker, raw: bytes) -> Answer:
    """``POST /attest``."""
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return refusal(400, "malformed", "not JSON")
    if not isinstance(body, dict) or not is_nonce(body.get("nonce")):
        return refusal(400, "malformed", "nonce must be 16 to 64 letters and digits")
    asked = body.keys() - {"nonce"}
    if body.get("kind") == SAFETY and asked == {"kind", "config"}:
        return _safety(checker, body["nonce"], body["config"])
    if body.get("kind") == HEALTH and asked == {"kind", "environments"}:
        return _health(checker, body["nonce"], body["environments"])
    return refusal(400, "malformed", "not a question of this version")


class CheckerHandler(JsonHandler):
    checker: Checker  # set by make_server on a per-server subclass

    def do_GET(self) -> None:  # noqa: N802
        known = self.path == "/healthz"
        self.send_answer((200, b'{"ok":true}\n') if known else refusal(404, "not_found"))

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/attest":
            return self.send_answer(refusal(404, "not_found"))
        body = self.read_body()
        if body is None:
            return self.send_answer(refusal(400, "malformed", "no usable Content-Length"))
        answer = attest(self.checker, body)
        if answer[0] != 200:
            print(f"checker: {answer[1].decode().strip()}", file=sys.stderr, flush=True)
        self.send_answer(answer)


def make_server(host: str, port: int, checker: Checker) -> BoundedServer:
    handler = type("ClausewallCheckerHandler", (CheckerHandler,), {"checker": checker})
    return serve_json(host, port, handler)
