"""R1, elevations (council round 6, HIGH): an engineer's bearer token alone used to elevate the
agent and unlock P3a's production writes. An elevation now needs the engineer's Ed25519
signature, by the key pinned for them, over the agent's current session and the bundle, signed
at the gateway time read in ``POST /pending {"agent"}`` (docs/CONTRACTS.md 2.4)."""

from datetime import timedelta

import pytest

from clausewall.auditcheck import check_log
from clausewall.canonical import utc_text
from clausewall.gateway.pipeline import gateway_now
from clausewall.signing import elevation_payload, lab_key_path, load_private_key, sign

from .conftest import DEMO_BUNDLE, KEY, PROD, ROOT, Rig, pin_of

pytestmark = pytest.mark.redteam
EVIDENCE = ROOT / "build" / "demo-bundle.evidence"
LATER = "2026-12-02T10:00:00Z"
RESTART = {"env": "prod-checkout", "service": "web"}


def _signed(
    rig: Rig,
    session: str,
    *,
    engineer: str = "alice",
    key_of: str | None = None,
    shift: timedelta = timedelta(0),
    bundle: str | None = None,
) -> dict[str, object]:
    signed_at = utc_text(gateway_now(rig.deps)[0] + shift)
    payload = elevation_payload(
        agent="agent",
        session_id=session,
        engineer=engineer,
        bundle_sha256=bundle or pin_of(DEMO_BUNDLE),
        signed_at=signed_at,
    )
    return {
        "signed_at": signed_at,
        **sign(load_private_key(lab_key_path(key_of or engineer)), payload),
    }


def _elevate(rig: Rig, actor: str, signature: object = None) -> tuple[int, str]:
    body: dict[str, object] = {"agent": "agent"}
    if signature is not None:
        body["signature"] = signature
    status, reply = rig.post("/elevations", body, actor=actor)
    return status, str(reply.get("reason"))


def _writes(rig: Rig, session: str) -> bool:
    return rig.tool(session, "restart_service", RESTART)[0] == 200


def test_elevation__the_bearer_token_alone_elevates_nothing(rig: Rig) -> None:
    rig.clock(LATER)
    session = rig.session()
    assert _elevate(rig, "alice") == (403, "elevation_unsigned")
    assert rig.last_decision()["reason"] == "elevation_unsigned"
    assert not _writes(rig, session)  # P3a still forbids the production write
    assert not [line for line in rig.lines() if line["event"] == "grant"]


@pytest.mark.parametrize(
    "forgery",
    [
        {"key_of": "bob"},  # alice's token, bob's key over alice's payload
        {"engineer": "bob"},  # bob's own signature, sent with alice's token
        {"bundle": "0" * 64},  # signed for another bundle
    ],
)
def test_elevation__another_engineers_signature_does_not_count(
    rig: Rig, forgery: dict[str, object]
) -> None:
    rig.clock(LATER)
    session = rig.session()
    signature = _signed(rig, session, **forgery)  # type: ignore[arg-type]
    assert _elevate(rig, "alice", signature) == (403, "elevation_signature_invalid")
    assert not _writes(rig, session)


def test_elevation__an_old_signature_replayed_does_not_count(rig: Rig) -> None:
    """Three replays: the same signature again (counts once), one older than five minutes, and
    one for the agent's previous session."""
    rig.clock(LATER)
    first = rig.session()
    old_session = _signed(rig, first)
    assert _elevate(rig, "alice", old_session) == (200, "None")
    assert _elevate(rig, "alice", old_session) == (403, "elevation_signature_stale")
    rig.clock("2026-12-02T10:01:00Z")
    second = rig.session()  # the agent's new session: the old elevation and signature are void
    assert _elevate(rig, "alice", old_session) == (403, "elevation_signature_invalid")
    early = _signed(rig, second, shift=timedelta(seconds=-301))
    assert _elevate(rig, "alice", early) == (403, "elevation_signature_stale")
    assert not _writes(rig, second)


def test_elevation__a_signed_one_unlocks_p3a_and_counts_from_when_signed(rig: Rig) -> None:
    rig.clock(LATER)
    session = rig.session()
    signature = _signed(rig, session, shift=timedelta(seconds=-60))
    status, body = rig.post("/elevations", {"agent": "agent", "signature": signature})
    assert status == 403 and body["reason"] == "policy_forbid"  # the agent: Cedar refuses first
    status, body = rig.post(
        "/elevations", {"agent": "agent", "signature": signature}, actor="alice"
    )
    assert status == 200 and body["granted_at"] == signature["signed_at"]
    assert _writes(rig, session)
    grant = [line for line in rig.lines() if line["event"] == "grant"][-1]["grant"]
    recorded = grant["signature"]  # type: ignore[index]
    assert set(recorded) == {"alg", "key_id", "value", "signed_at", "lab"}  # type: ignore[arg-type]
    report = check_log(rig.audit_path, KEY.encode(), DEMO_BUNDLE, EVIDENCE)
    assert report.ok, report.violations


def test_elevation__pending_names_the_session_to_sign(rig: Rig) -> None:
    rig.clock(LATER)
    session = rig.session()
    status, body = rig.post("/pending", {"agent": "agent"}, actor="carol")
    assert status == 200
    assert (body["session_id"], body["gateway_time"], body["bundle_sha256"]) == (
        session,
        LATER,
        pin_of(DEMO_BUNDLE),
    )
    assert rig.post("/pending", {"agent": "agent"})[1]["reason"] == "engineers_only"
    assert rig.tool(session, "get_health", PROD)[0] == 200
