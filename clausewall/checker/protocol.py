"""What the checker signs and how it is verified (pure functions).

An **attestation** answers one gateway call. Both kinds carry ``type``, ``kind``, ``nonce`` and
``checked_at`` (the checker's clock), and

- ``kind: safety``: ``config_sha256`` (the config checked), ``result`` (``passed`` or ``failed``),
  ``failures`` (the ids of the checks it failed) and ``rules_sha256`` (the rule file used);
- ``kind: health``: ``readings``, for each environment probed its ``status`` and the
  ``config_sha256`` of the config it runs (null for none). One that did not answer is left out.

The nonce is derived from the receipt id of the call (``nonce_for``), which the gateway draws at
random: an attestation made for another call, earlier or later, never verifies for this one.

A **record** is ``{"attestation", "signature"}``; the audit log keeps it whole."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from clausewall.canonical import canonical_json
from clausewall.signed_link import encode_key, signature_problem
from clausewall.signing import sign

ATTESTATION_TYPE = "clausewall.checker.attestation.v1"
SAFETY: Literal["safety"] = "safety"
HEALTH: Literal["health"] = "health"
PASSED, FAILED = "passed", "failed"
STATUSES = ("healthy", "degraded", "down")  # what a probe may say
Record = Mapping[str, object]
# The public half of lab/checker/*.pem, whose private half is published: never a real key.
LAB_PUBLIC_KEY = "DmM36HgndsJzyRN/QtWPhwCuGbL7w2sUKlS2T6Oaljs="
_COMMON = {"type", "kind", "nonce", "checked_at"}
_SAFETY_KEYS = _COMMON | {"config_sha256", "result", "failures", "rules_sha256"}
_HEALTH_KEYS = _COMMON | {"readings"}


class CheckerError(RuntimeError):
    """No usable attestation; ``code`` is a fixed word for the audit log."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass(frozen=True)
class SafetyResult:
    config_sha256: str
    failures: tuple[str, ...]
    rules_sha256: str

    @property
    def result(self) -> str:
        return FAILED if self.failures else PASSED

    def payload(self) -> dict[str, object]:
        return {
            "kind": SAFETY,
            "config_sha256": self.config_sha256,
            "result": self.result,
            "failures": list(self.failures),
            "rules_sha256": self.rules_sha256,
        }


@dataclass(frozen=True)
class Probed:
    status: str  # one of STATUSES
    config_sha256: str | None  # of the config it runs


@dataclass(frozen=True)
class HealthResult:
    readings: Mapping[str, Probed]

    def payload(self) -> dict[str, object]:
        readings = {
            env: {"status": seen.status, "config_sha256": seen.config_sha256}
            for env, seen in self.readings.items()
        }
        return {"kind": HEALTH, "readings": readings}


@dataclass(frozen=True)
class Attestation[R: (SafetyResult, HealthResult)]:
    result: R
    nonce: str
    checked_at: str
    record: Record


def is_lab_key(public: bytes) -> bool:
    return encode_key(public) == LAB_PUBLIC_KEY


def nonce_for(receipt_id: str) -> str:
    return hashlib.sha256(f"clausewall.checker:{receipt_id}".encode()).hexdigest()


def signed_record(
    key: Ed25519PrivateKey, result: SafetyResult | HealthResult, nonce: str, checked_at: str
) -> bytes:
    payload = {
        "type": ATTESTATION_TYPE,
        "nonce": nonce,
        "checked_at": checked_at,
        **result.payload(),
    }
    return canonical_json({"attestation": payload, "signature": sign(key, payload)}) + b"\n"


def _malformed(detail: str) -> CheckerError:
    return CheckerError("checker_malformed", detail)


def _safety(body: Mapping[str, object]) -> SafetyResult:
    failures = body["failures"]
    config, rules = body["config_sha256"], body["rules_sha256"]
    if not isinstance(failures, list) or not all(isinstance(item, str) for item in failures):
        raise _malformed("failures is not a list of check ids")
    if not isinstance(config, str) or not isinstance(rules, str):
        raise _malformed("a hash is missing")
    result = SafetyResult(config, tuple(failures), rules)
    if body["result"] != result.result:
        raise _malformed("the result contradicts the failures")
    return result


def _health(body: Mapping[str, object]) -> HealthResult:
    readings = body["readings"]
    if not isinstance(readings, dict):
        raise _malformed("readings is not an object")
    seen = {}
    for env, reading in readings.items():
        if not isinstance(reading, dict) or reading.keys() != {"status", "config_sha256"}:
            raise _malformed("a reading has the wrong fields")
        config = reading["config_sha256"]
        if reading["status"] not in STATUSES or not (config is None or isinstance(config, str)):
            raise _malformed("a reading has the wrong values")
        seen[env] = Probed(reading["status"], config)
    return HealthResult(seen)


def _open(raw: bytes, public: bytes, keys: set[str], kind: str) -> tuple[dict[str, object], Record]:
    """The signed statement of ``kind`` in ``raw``, its signature verified."""
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise _malformed("not JSON") from exc
    if not isinstance(record, dict) or record.keys() != {"attestation", "signature"}:
        raise _malformed("not a signed attestation")
    body = record["attestation"]
    problem = signature_problem(public, "checker", body, record["signature"]) if isinstance(
        body, dict
    ) else "no statement"  # fmt: skip
    if problem is not None:
        raise CheckerError("checker_forged", problem)
    if body.get("type") != ATTESTATION_TYPE or body.get("kind") != kind or body.keys() != keys:
        raise CheckerError("checker_other_subject", f"not a {kind} attestation of this version")
    if not isinstance(body["nonce"], str) or not isinstance(body["checked_at"], str):
        raise _malformed("no nonce or time")
    return body, record


def read_safety(raw: bytes, public: bytes) -> Attestation[SafetyResult]:
    """A signed safety attestation; raises CheckerError unless it verifies and is well formed."""
    body, record = _open(raw, public, _SAFETY_KEYS, SAFETY)
    return Attestation(_safety(body), str(body["nonce"]), str(body["checked_at"]), record)


def read_health(raw: bytes, public: bytes) -> Attestation[HealthResult]:
    """A signed health attestation; raises CheckerError unless it verifies and is well formed."""
    body, record = _open(raw, public, _HEALTH_KEYS, HEALTH)
    return Attestation(_health(body), str(body["nonce"]), str(body["checked_at"]), record)
