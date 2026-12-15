"""The gateway's side of the witness, and the plain fetch the audit commands use.

Every answer is checked against the pinned witness key and the nonce of this request, so a
replayed, forged or misdirected receipt counts as no receipt. No proxies, no redirects."""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from urllib.parse import urlencode

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from clausewall.signed_link import Answer, LinkError, exchange, new_nonce, refusal_text
from clausewall.signing import sign

from .protocol import (
    AuditLine,
    Checkpoint,
    Statement,
    WitnessError,
    checkpoint_payload,
    read_record,
)

TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class WitnessSettings:
    url: str
    public_key: bytes  # the witness's, pinned in the gateway's configuration
    log_id: str
    signing_key: Ed25519PrivateKey = field(repr=False)  # the gateway's own
    timeout: float = TIMEOUT_SECONDS


def request(method: str, url: str, body: bytes | None, timeout: float) -> Answer:
    """One bounded HTTP exchange; raises WitnessError when there is no complete answer."""
    try:
        return exchange(method, url, body, timeout)
    except LinkError as exc:
        raise WitnessError(f"witness {exc}") from exc


def _accepted(status: int, raw: bytes) -> bytes:
    if status == 200:
        return raw
    raise WitnessError(f"the witness refused ({status}) {refusal_text(raw)}")


def fetch_latest(url: str, log_id: str, nonce: str, timeout: float = TIMEOUT_SECONDS) -> bytes:
    """The raw signed answer of ``GET /latest``; the caller verifies it."""
    query = urlencode({"log_id": log_id, "nonce": nonce})
    return _accepted(*request("GET", f"{url.rstrip('/')}/latest?{query}", None, timeout))


class WitnessClient:
    """What ``AuditLog`` needs from a witness: its newest checkpoint, and a receipt."""

    def __init__(self, settings: WitnessSettings) -> None:
        self._settings = settings

    def latest(self) -> Statement:
        own, nonce = self._settings, new_nonce()
        return self._checked(fetch_latest(own.url, own.log_id, nonce, own.timeout), nonce)

    def submit(self, lines: Sequence[AuditLine]) -> Checkpoint:
        """Send the new lines and return the receipt's checkpoint; raises WitnessError unless
        the witness signed exactly the last of them."""
        own, nonce = self._settings, new_nonce()
        payload = checkpoint_payload(own.log_id, nonce, lines)
        body = json.dumps({"checkpoint": payload, "signature": sign(own.signing_key, payload)})
        raw = _accepted(
            *request("POST", f"{own.url.rstrip('/')}/checkpoint", body.encode(), own.timeout)
        )
        receipt = self._checked(raw, nonce).checkpoint
        if receipt != Checkpoint(int(str(payload["line_count"])), str(payload["head"])):
            raise WitnessError("the receipt is for another checkpoint")
        return receipt

    def _checked(self, raw: bytes, nonce: str) -> Statement:
        statement = read_record(raw, self._settings.public_key)
        if statement.nonce != nonce:
            raise WitnessError("the receipt answers another request (replayed)")
        if statement.log_id != self._settings.log_id:
            raise WitnessError("the receipt is about another log")
        return statement
