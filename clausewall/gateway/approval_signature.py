"""The approver's Ed25519 signature on ``POST /approvals`` (docs/CONTRACTS.md section 2.3).

A bearer token says who is calling; it is not enough to approve. The body must carry
``signature``: ``{"signed_at", "value"}`` (``alg`` and ``key_id`` optional), the approver's
signature by the key pinned for them in the bundle (manifest ``engineer_keys``) over the held
call exactly as the gateway holds it (``clausewall.signing.approval_payload``). ``signed_at`` is
the gateway time the engineer read in ``POST /pending``: not before the call was held, not after
the gateway's now, and at most ``MAX_AGE_SECONDS`` old. The approval counts from ``signed_at``,
not from when it arrived: a stolen token replaying an old signature cannot refresh an approval.
"""

from collections.abc import Mapping
from datetime import datetime

from clausewall.canonical import parse_utc_text
from clausewall.gateway.state import HeldCall
from clausewall.signing import (
    ALGORITHM,
    APPROVAL_MAX_AGE_SECONDS,
    EngineerKeys,
    approval_payload,
    key_id,
    verify,
)

MAX_AGE_SECONDS = APPROVAL_MAX_AGE_SECONDS
UNSIGNED = "approval_unsigned"
INVALID = "approval_signature_invalid"
STALE = "approval_signature_stale"
REASONS = (UNSIGNED, INVALID, STALE)


def _signed_at(signature: Mapping[str, object]) -> datetime | None:
    value = signature.get("signed_at")
    try:
        return parse_utc_text(value) if isinstance(value, str) else None
    except ValueError:
        return None


def check_signature(
    keys: EngineerKeys | None,
    approver: str,
    request_id: str,
    held: HeldCall,
    signature: object,
    now: datetime,
) -> tuple[str | None, dict[str, object]]:
    """(None, what the grant line records) when the signature counts; else (reason, {})."""
    if not isinstance(signature, Mapping) or keys is None or approver not in keys.keys:
        return UNSIGNED, {}
    signed_at = _signed_at(signature)
    value = signature.get("value")
    if (
        signed_at is None
        or not isinstance(value, str)
        or signature.get("alg", ALGORITHM) != ALGORITHM
    ):
        return INVALID, {}
    payload = approval_payload(
        request_id=request_id,
        approver=approver,
        requester=held.requester,
        tool=held.tool,
        resource=held.resource,
        args_sha256=held.args_sha256,
        evaluated_as=held.evaluated_as,
        signed_at=str(signature["signed_at"]),
    )
    public = keys.keys[approver]
    record = {"alg": ALGORITHM, "key_id": key_id(public), "value": value}
    if verify(keys, approver, payload, {**record, **_claimed_key(signature)}) is not None:
        return INVALID, {}
    if not held.held_at <= signed_at <= now or (now - signed_at).total_seconds() > MAX_AGE_SECONDS:
        return STALE, {}
    return None, {
        **record,
        "signed_at": payload["signed_at"],
        "requester": held.requester,
        "lab": keys.lab,
    }


def _claimed_key(signature: Mapping[str, object]) -> dict[str, object]:
    """A ``key_id`` the client named must be the pinned one (``verify`` checks it)."""
    return {"key_id": signature["key_id"]} if "key_id" in signature else {}
