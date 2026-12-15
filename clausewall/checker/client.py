"""The gateway's side of the checker. An answer counts only if it is signed with the pinned key and
is about this call: its nonce, the environments or config asked about, and the time."""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from clausewall.canonical import parse_utc_text, sha256_json
from clausewall.signed_link import Answer, LinkError, exchange, refusal_text

from .protocol import (
    HEALTH,
    SAFETY,
    Attestation,
    CheckerError,
    HealthResult,
    SafetyResult,
    nonce_for,
    read_health,
    read_safety,
)

TIMEOUT_SECONDS = 2.0
MAX_CLOCK_SKEW = timedelta(seconds=60)  # between the gateway's clock and the checker's
Send = Callable[[bytes], Answer]  # raises LinkError


@dataclass(frozen=True)
class CheckerSettings:
    url: str
    public_key: bytes  # pinned in the gateway's configuration
    timeout: float = TIMEOUT_SECONDS


def http_sender(settings: CheckerSettings) -> Send:
    url = f"{settings.url.rstrip('/')}/attest"
    return lambda body: exchange("POST", url, body, settings.timeout)


class CheckerClient:
    """Both calls raise CheckerError when there is no attestation to rely on."""

    def __init__(
        self,
        public_key: bytes,
        send: Send,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._public_key = public_key
        self._send = send
        self._clock = clock

    def safety(self, receipt_id: str, config: Mapping[str, object]) -> Attestation[SafetyResult]:
        raw = self._ask({"kind": SAFETY, "nonce": nonce_for(receipt_id), "config": config})
        signed = read_safety(raw, self._public_key)
        self._check_fresh(signed.nonce, signed.checked_at, receipt_id)
        if signed.result.config_sha256 != sha256_json(config):
            raise CheckerError("checker_other_subject", "another config")
        return signed

    def health(self, receipt_id: str, environments: Sequence[str]) -> Attestation[HealthResult]:
        """The environments that answered; at least one, and none that was not asked about."""
        question = {"kind": HEALTH, "nonce": nonce_for(receipt_id), "environments": environments}
        signed = read_health(self._ask(question), self._public_key)
        self._check_fresh(signed.nonce, signed.checked_at, receipt_id)
        seen = signed.result.readings.keys()
        if not seen or not seen <= set(environments):
            raise CheckerError("checker_other_subject", "another environment")
        return signed

    def _ask(self, question: Mapping[str, object]) -> bytes:
        try:
            status, raw = self._send(json.dumps(question).encode())
        except LinkError as exc:
            raise CheckerError("checker_unreachable", str(exc)) from exc
        if status != 200:
            raise CheckerError("checker_refused", f"({status}) {refusal_text(raw)}")
        return raw

    def _check_fresh(self, nonce: str, checked_at: str, receipt_id: str) -> None:
        if nonce != nonce_for(receipt_id):
            raise CheckerError("checker_replayed", "an answer to another call")
        try:
            skew = abs(self._clock() - parse_utc_text(checked_at))
        except ValueError as exc:
            raise CheckerError("checker_malformed", "checked_at is not a time") from exc
        if skew > MAX_CLOCK_SKEW:
            raise CheckerError("checker_clock", f"its clock is {skew} away from the gateway's")
