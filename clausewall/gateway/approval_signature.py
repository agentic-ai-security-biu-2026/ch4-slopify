"""The engineer's Ed25519 signature on ``POST /approvals`` and ``POST /elevations``
(docs/CONTRACTS.md sections 2.3, 2.4).

A bearer token says who is calling; it is not enough to approve or to elevate. The body must
carry ``signature``: ``{"signed_at", "value"}`` (``alg`` and ``key_id`` optional), by the key
pinned for the engineer in the bundle (manifest ``engineer_keys``).

- An approval signs the held call exactly as the gateway holds it, the random nonce drawn when it
  was held and the bundle's sha256 (``clausewall.signing.approval_payload``).
- An elevation signs the agent, its current session, the engineer and the bundle's sha256
  (``clausewall.signing.elevation_payload``).

``signed_at`` is the gateway time the engineer read in ``POST /pending``: not after the gateway's
now, at most 300 s old, for an approval not before the call was held, and for an elevation later
than this engineer's previous elevation of this session (a replay never counts twice). The grant
counts from ``signed_at``, not from when it arrived: a stolen token replaying an old signature
cannot refresh it.
"""

from collections.abc import Mapping
from datetime import datetime

from clausewall.canonical import parse_utc_text
from clausewall.gateway.state import HeldCall
from clausewall.signing import (
    ALGORITHM,
    APPROVAL_MAX_AGE_SECONDS,
    ELEVATION_MAX_AGE_SECONDS,
    EngineerKeys,
    approval_payload,
    elevation_payload,
    key_id,
    verify,
)

UNSIGNED = "approval_unsigned"
INVALID = "approval_signature_invalid"
STALE = "approval_signature_stale"
REASONS = (UNSIGNED, INVALID, STALE)
ELEVATION_UNSIGNED = "elevation_unsigned"
ELEVATION_INVALID = "elevation_signature_invalid"
ELEVATION_STALE = "elevation_signature_stale"
ELEVATION_REASONS = (ELEVATION_UNSIGNED, ELEVATION_INVALID, ELEVATION_STALE)

Checked = tuple[str | None, dict[str, object]]


def _signed_at(signature: Mapping[str, object]) -> datetime | None:
    value = signature.get("signed_at")
    try:
        return parse_utc_text(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _well_formed(
    keys: EngineerKeys | None, engineer: str, signature: object
) -> tuple[bool, datetime | None]:
    """(signed at all, its time if well formed): unsigned when there is no signature object or
    no key pinned for the engineer; malformed (None) without a time, a value or ed25519."""
    if not isinstance(signature, Mapping) or keys is None or engineer not in keys.keys:
        return False, None
    signed_at = _signed_at(signature)
    if (
        signed_at is None
        or not isinstance(signature.get("value"), str)
        or signature.get("alg", ALGORITHM) != ALGORITHM
    ):
        return True, None
    return True, signed_at


def _record(
    keys: EngineerKeys, engineer: str, signature: Mapping[str, object]
) -> dict[str, object]:
    """What a grant line records of a verified signature."""
    return {
        "alg": ALGORITHM,
        "key_id": key_id(keys.keys[engineer]),
        "value": signature["value"],
        "signed_at": signature["signed_at"],
        "lab": keys.lab,
    }


def _too_old(signed_at: datetime, now: datetime, max_age: int) -> bool:
    return signed_at > now or (now - signed_at).total_seconds() > max_age


def check_signature(
    keys: EngineerKeys | None,
    approver: str,
    request_id: str,
    held: HeldCall,
    signature: object,
    now: datetime,
    bundle_sha256: str,
) -> Checked:
    """(None, what the grant line records) when the approval signature counts; else (reason, {})."""
    signed, signed_at = _well_formed(keys, approver, signature)
    if not signed or keys is None or not isinstance(signature, Mapping):
        return UNSIGNED, {}
    if signed_at is None:
        return INVALID, {}
    payload = approval_payload(
        request_id=request_id,
        approver=approver,
        requester=held.requester,
        tool=held.tool,
        resource=held.resource,
        args_sha256=held.args_sha256,
        evaluated_as=held.evaluated_as,
        nonce=held.nonce,
        bundle_sha256=bundle_sha256,
        signed_at=str(signature["signed_at"]),
    )
    if verify(keys, approver, payload, signature) is not None:
        return INVALID, {}
    if signed_at < held.held_at or _too_old(signed_at, now, APPROVAL_MAX_AGE_SECONDS):
        return STALE, {}
    recorded = _record(keys, approver, signature)
    return None, {**recorded, "requester": held.requester, "nonce": held.nonce}


def check_elevation_signature(
    keys: EngineerKeys | None,
    engineer: str,
    agent: str,
    session_id: str,
    signature: object,
    now: datetime,
    bundle_sha256: str,
    previous: datetime | None,
) -> Checked:
    """(None, what the grant line records) when the elevation signature counts; else (reason,
    {}). ``previous``: when this engineer last elevated this session (a replay is stale)."""
    signed, signed_at = _well_formed(keys, engineer, signature)
    if not signed or keys is None or not isinstance(signature, Mapping):
        return ELEVATION_UNSIGNED, {}
    if signed_at is None:
        return ELEVATION_INVALID, {}
    payload = elevation_payload(
        agent=agent,
        session_id=session_id,
        engineer=engineer,
        bundle_sha256=bundle_sha256,
        signed_at=str(signature["signed_at"]),
    )
    if verify(keys, engineer, payload, signature) is not None:
        return ELEVATION_INVALID, {}
    replayed = previous is not None and signed_at <= previous
    if replayed or _too_old(signed_at, now, ELEVATION_MAX_AGE_SECONDS):
        return ELEVATION_STALE, {}
    return None, _record(keys, engineer, signature)
