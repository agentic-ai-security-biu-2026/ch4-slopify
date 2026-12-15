"""``approval_signature``: the checks behind ``approval_*`` and ``elevation_*`` reasons, one at
a time, without a gateway (docs/CONTRACTS.md 2.3, 2.4)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from clausewall.canonical import utc_text
from clausewall.gateway.approval_signature import (
    ELEVATION_INVALID,
    ELEVATION_STALE,
    ELEVATION_UNSIGNED,
    INVALID,
    STALE,
    UNSIGNED,
    check_elevation_signature,
    check_signature,
)
from clausewall.gateway.state import HeldCall
from clausewall.signing import (
    approval_payload,
    elevation_payload,
    lab_key_path,
    load_keys_file,
    load_private_key,
    sign,
)

ROOT = Path(__file__).resolve().parents[3]
KEYS = load_keys_file((ROOT / "policies" / "engineers.pub.yaml").read_bytes())
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
BUNDLE = "b" * 64
SESSION = "s-" + "1" * 32
HELD = HeldCall(
    requester="Agent::agent",
    tool="delete_environment",
    resource="Environment::prod-checkout",
    tier="production",
    args='{"env":"prod-checkout"}',
    args_truncated=False,
    args_sha256="a" * 64,
    held_at=NOW - timedelta(minutes=10),
    policy_ids=("P2-two-approvers",),
    clauses=("P2",),
    nonce="9" * 32,
)


def _approval(signer: str = "alice", at: datetime = NOW, **change: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "request_id": "r" * 32,
        "approver": "alice",
        "requester": HELD.requester,
        "tool": HELD.tool,
        "resource": HELD.resource,
        "args_sha256": HELD.args_sha256,
        "evaluated_as": None,
        "nonce": HELD.nonce,
        "bundle_sha256": BUNDLE,
        "signed_at": utc_text(at),
        **change,
    }
    payload = approval_payload(**fields)  # type: ignore[arg-type]
    return {"signed_at": utc_text(at), **sign(load_private_key(lab_key_path(signer)), payload)}


def _check(signature: object, keys: object = KEYS) -> str | None:
    return check_signature(keys, "alice", "r" * 32, HELD, signature, NOW, BUNDLE)[0]  # type: ignore[arg-type]


def test_a_good_approval_is_recorded_with_its_nonce() -> None:
    problem, recorded = check_signature(KEYS, "alice", "r" * 32, HELD, _approval(), NOW, BUNDLE)
    assert problem is None
    assert recorded["nonce"] == HELD.nonce and recorded["signed_at"] == utc_text(NOW)
    assert set(recorded) == {"alg", "key_id", "value", "signed_at", "requester", "nonce", "lab"}


@pytest.mark.parametrize(
    ("signature", "reason"),
    [
        (None, UNSIGNED),
        ("text", UNSIGNED),
        ({**_approval(), "signed_at": "now"}, INVALID),
        ({**_approval(), "value": 7}, INVALID),
        ({**_approval(), "alg": "hmac"}, INVALID),
        (_approval(nonce="0" * 32), INVALID),
        (_approval(bundle_sha256="0" * 64), INVALID),
        (_approval(signer="bob"), INVALID),
        (_approval(at=NOW - timedelta(seconds=301)), STALE),
        (_approval(at=NOW + timedelta(seconds=1)), STALE),
        (_approval(at=HELD.held_at - timedelta(seconds=1)), STALE),
    ],
)
def test_an_approval_signature_that_does_not_count(signature: object, reason: str) -> None:
    assert _check(signature) == reason


def test_exactly_300_seconds_still_counts_and_no_keys_means_unsigned() -> None:
    assert _check(_approval(at=NOW - timedelta(seconds=300))) is None
    assert _check(_approval(), keys=None) == UNSIGNED


def _elevation(signer: str = "alice", at: datetime = NOW, **change: str) -> dict[str, object]:
    fields = {
        "agent": "agent",
        "session_id": SESSION,
        "engineer": "alice",
        "bundle_sha256": BUNDLE,
        "signed_at": utc_text(at),
        **change,
    }
    payload = elevation_payload(**fields)
    return {"signed_at": utc_text(at), **sign(load_private_key(lab_key_path(signer)), payload)}


def _elevate(
    signature: object, previous: datetime | None = None, keys: object = KEYS
) -> str | None:
    return check_elevation_signature(
        keys,  # type: ignore[arg-type]
        "alice",
        "agent",
        SESSION,
        signature,
        NOW,
        BUNDLE,
        previous,
    )[0]


@pytest.mark.parametrize(
    ("signature", "previous", "reason"),
    [
        (_elevation(), None, None),
        (None, None, ELEVATION_UNSIGNED),
        ({**_elevation(), "signed_at": 1}, None, ELEVATION_INVALID),
        (_elevation(signer="bob"), None, ELEVATION_INVALID),  # another engineer's signature
        (_elevation(session_id="s-old"), None, ELEVATION_INVALID),  # an earlier session
        (_elevation(bundle_sha256="0" * 64), None, ELEVATION_INVALID),  # another bundle
        (_elevation(engineer="bob"), None, ELEVATION_INVALID),
        (_elevation(agent="other"), None, ELEVATION_INVALID),
        (_elevation(at=NOW - timedelta(seconds=301)), None, ELEVATION_STALE),
        (_elevation(at=NOW + timedelta(seconds=1)), None, ELEVATION_STALE),
        (_elevation(at=NOW - timedelta(seconds=300)), None, None),
        (_elevation(), NOW, ELEVATION_STALE),  # the same signature again: a replay
        (_elevation(), NOW - timedelta(seconds=1), None),  # a newer one counts
    ],
)
def test_an_elevation_signature(signature: object, previous: datetime | None, reason: str) -> None:
    assert _elevate(signature, previous) == reason


def test_an_elevation_without_pinned_keys_is_unsigned() -> None:
    assert _elevate(_elevation(), keys=None) == ELEVATION_UNSIGNED


def test_the_alg_check_itself_refuses_another_algorithm() -> None:
    """Mutation A4 (council round 8): the ``alg`` check in ``_well_formed`` was untested, since
    ``verify`` refuses another algorithm too. On its own: another ``alg`` is malformed before
    any key is used; no ``alg`` at all is read as ed25519 (and left to ``verify``)."""
    from clausewall.gateway.approval_signature import _well_formed

    good = _approval()
    assert _well_formed(KEYS, "alice", good) == (True, NOW)
    assert _well_formed(KEYS, "alice", {**good, "alg": "hmac"}) == (True, None)
    assert _well_formed(KEYS, "alice", {**good, "alg": "ED25519"}) == (True, None)
    without = {k: v for k, v in good.items() if k != "alg"}
    assert _well_formed(KEYS, "alice", without) == (True, NOW)
    assert _check(without) == INVALID  # and verify still refuses it
