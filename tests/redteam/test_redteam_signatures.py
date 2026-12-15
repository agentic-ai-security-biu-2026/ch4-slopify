"""R1, approvals and sign-offs: a bearer token, a hand-edited file or a borrowed signature no
longer approves anything. Each approval must be signed by the approver's pinned Ed25519 key over
the held call exactly as the gateway holds it; each sign-off by the signer's key over today's
statement. What stays open is key custody (lab keys are published; a compromised engineer
machine signs whatever it is told): docs/REDTEAM.md R1."""

import json
import shutil
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path

import pytest

from clausewall.auditcheck import AuditCheckInputError, check_log
from clausewall.bundle import MANIFEST, seal_bundle
from clausewall.canonical import utc_text
from clausewall.gateway.pending import held_record
from clausewall.gateway.pipeline import gateway_now
from clausewall.gateway.state import pending_request
from clausewall.signing import (
    approval_payload_of,
    lab_key_path,
    load_private_key,
    sign,
)

from .conftest import DEMO_BUNDLE, KEY, PROD, ROOT, Rig, StartRig, pin_of

pytestmark = pytest.mark.redteam
EVIDENCE = ROOT / "build" / "demo-bundle.evidence"
LATER = "2026-12-02T10:00:00Z"  # outside every freeze window


def _signature(
    rig: Rig,
    request_id: str,
    *,
    approver: str = "alice",
    key_of: str | None = None,
    shift: timedelta = timedelta(0),
    bundle: str | None = None,
    **changes: object,
) -> dict[str, object]:
    """A signature as ``clausewall approve`` makes it, with one thing changed at a time: the
    key (``key_of``), the signing time (``shift`` from the gateway's now), the bundle or a
    payload field."""
    pending = pending_request(rig.deps.store.snapshot(), request_id)
    assert pending is not None and rig.deps.bundle is not None
    signed_at = utc_text(gateway_now(rig.deps)[0] + shift)
    record = {**held_record(request_id, pending), **changes}
    payload = approval_payload_of(record, approver, signed_at, bundle or rig.deps.bundle.sha256)
    private = load_private_key(lab_key_path(key_of or approver))
    return {"signed_at": signed_at, **sign(private, payload)}


def _approve(rig: Rig, actor: str, request_id: str, signature: object = None) -> tuple[int, str]:
    body: dict[str, object] = {"request_id": request_id}
    if signature is not None:
        body["signature"] = signature
    status, reply = rig.post("/approvals", body, actor=actor)
    return status, str(reply.get("reason"))


def _held(rig: Rig) -> tuple[str, str]:
    session = rig.session()
    rig.elevate()
    return session, rig.held(session)


def _still_held(rig: Rig, session: str) -> bool:
    status, reply = rig.tool(session, "delete_environment", PROD)
    return (status, reply.get("reason")) == (403, "approval_required")


def test_approval__the_bearer_token_alone_approves_nothing(rig: Rig) -> None:
    session, request = _held(rig)
    assert _approve(rig, "alice", request) == (403, "approval_unsigned")
    assert _approve(rig, "bob", request) == (403, "approval_unsigned")
    assert rig.last_decision()["reason"] == "approval_unsigned"
    assert _still_held(rig, session)
    assert rig.slopify()["destructive_ops"] == 0


@pytest.mark.parametrize(
    ("forgery", "reason"),
    [
        ({"key_of": "bob"}, "approval_signature_invalid"),  # alice's token, bob's key
        ({"args_sha256": "0" * 64}, "approval_signature_invalid"),  # signed for other args
        ({"tool": "restart_service"}, "approval_signature_invalid"),  # for another tool
        ({"requester": "Engineer::bob"}, "approval_signature_invalid"),  # another requester
        ({"evaluated_as": "drop_database"}, "approval_signature_invalid"),  # read otherwise
        ({"approver": "bob"}, "approval_signature_invalid"),  # bob's own signature, sent by alice
        ({"nonce": "0" * 32}, "approval_signature_invalid"),  # for another hold of the call
        ({"bundle": "0" * 64}, "approval_signature_invalid"),  # for another bundle (replayed)
        ({"shift": timedelta(minutes=-6)}, "approval_signature_stale"),  # older than 5 minutes
        ({"shift": timedelta(minutes=1)}, "approval_signature_stale"),  # from the future
    ],
)
def test_approval__a_signature_for_anything_else_does_not_count(
    rig: Rig, forgery: dict[str, object], reason: str
) -> None:
    session, request = _held(rig)
    signature = _signature(rig, request, **forgery)  # type: ignore[arg-type]
    assert _approve(rig, "alice", request, signature) == (403, reason)
    good = _signature(rig, request, approver="bob")
    assert _approve(rig, "bob", request, good) == (200, "None")
    assert _still_held(rig, session)  # one approval counted: bob's


@pytest.mark.parametrize(
    "mangle",
    [
        lambda s: {**s, "value": "AAAA"},
        lambda s: {**s, "alg": "hmac"},
        lambda s: {**s, "key_id": "ed25519:0000000000000000"},
        lambda s: {**s, "signed_at": "yesterday"},
        lambda s: "not an object",
    ],
)
def test_approval__a_malformed_signature_does_not_count(rig: Rig, mangle) -> None:  # type: ignore[no-untyped-def]
    _, request = _held(rig)
    status, reason = _approve(rig, "alice", request, mangle(_signature(rig, request)))
    assert status == 403 and reason in {"approval_signature_invalid", "approval_unsigned"}


def test_approval__a_signature_before_the_hold_is_stale(rig: Rig) -> None:
    """Even signed by the right key over the right call, a time before the call was held is
    refused: nothing is pre-approved."""
    rig.clock(LATER)
    _, request = _held(rig)
    early = _signature(rig, request, shift=timedelta(seconds=-1))
    assert _approve(rig, "alice", request, early) == (403, "approval_signature_stale")


def test_approval__two_signed_approvals_let_the_call_run_and_audit_check_verifies_them(
    rig: Rig,
) -> None:
    session, request = _held(rig)
    for engineer in ("alice", "bob"):
        signature = _signature(rig, request, approver=engineer)
        assert _approve(rig, engineer, request, signature) == (200, "None")
    status, _ = rig.tool(session, "delete_environment", PROD)
    assert status == 200 and rig.slopify()["destructive_ops"] == 1
    grants = [line["grant"] for line in rig.lines() if line["event"] == "grant"]
    signed = [g["signature"] for g in grants if g["type"] == "approval"]  # type: ignore[index]
    assert [s["lab"] for s in signed] == [True, True]  # type: ignore[index]
    report = check_log(rig.audit_path, KEY.encode(), DEMO_BUNDLE, EVIDENCE)
    assert report.ok, report.violations
    assert any("lab keys" in item for item in report.unchecked)


def test_approval__a_signature_older_than_five_minutes_is_stale_by_age_alone(rig: Rig) -> None:
    """Held, signed at the gateway time read then, approved 301 s later: refused for age alone
    (held before it was signed, not in the future; only the 300 s limit is crossed). At exactly
    300 s it still counts."""
    rig.clock(LATER)
    session, request = _held(rig)
    alices = _signature(rig, request)
    bobs = _signature(rig, request, approver="bob")
    rig.clock("2026-12-02T10:05:00Z")
    assert _approve(rig, "bob", request, bobs) == (200, "None")
    rig.clock("2026-12-02T10:05:01Z")
    assert _approve(rig, "alice", request, alices) == (403, "approval_signature_stale")
    assert _still_held(rig, session)


def _nonce(rig: Rig, request: str) -> str:
    status, body = rig.post("/pending", {"request_id": request}, actor="bob")
    assert status == 200 and body["bundle_sha256"] == pin_of(DEMO_BUNDLE)
    return str(body["requests"][0]["nonce"])  # type: ignore[index]


def test_approval__an_agent_that_retries_cannot_void_a_signature_in_the_making(rig: Rig) -> None:
    """Found by a judge: each retry drew a new nonce (and hold time), so an agent polling its held
    call made every approval ``approval_signature_invalid``."""
    rig.clock(LATER)
    session, request = _held(rig)
    nonce, signature = _nonce(rig, request), _signature(rig, request)
    rig.clock("2026-12-02T10:02:00Z")
    for _ in range(5):
        assert rig.held(session) == request
    assert _nonce(rig, request) == nonce and len(nonce) == 32
    assert _approve(rig, "alice", request, signature) == (200, "None")


def test_approval__signatures_die_with_the_call_they_approved(rig: Rig) -> None:
    """Single use: once the approved call ran, the same call held again (same second, same id) is
    a new request, and every signature made for the first one is refused."""
    session, request = _held(rig)
    signatures = {name: _signature(rig, request, approver=name) for name in ("alice", "bob")}
    unsent = _signature(rig, request, approver="carol")
    for engineer, signature in signatures.items():
        assert _approve(rig, engineer, request, signature) == (200, "None")
    assert rig.tool(session, "delete_environment", PROD)[0] == 200

    assert rig.held(session) == request
    for engineer, signature in {**signatures, "carol": unsent}.items():
        assert _approve(rig, engineer, request, signature) == (403, "approval_signature_invalid")
    assert _still_held(rig, session) and rig.slopify()["destructive_ops"] == 1


def test_approval__a_retry_does_not_make_an_old_signature_young(rig: Rig) -> None:
    """Keeping the hold's nonce gives a late replay nothing: its age still counts from signing."""
    rig.clock(LATER)
    session, request = _held(rig)
    signature = _signature(rig, request)
    rig.clock("2026-12-02T10:05:01Z")
    assert rig.held(session) == request
    assert _approve(rig, "alice", request, signature) == (403, "approval_signature_stale")


def test_approval__a_retry_with_other_args_is_another_request(rig: Rig) -> None:
    session, request = _held(rig)
    signature = _signature(rig, request)
    other = rig.held(session, "delete_environment", {"env": "prod-payments"})
    assert other != request and _nonce(rig, other) != _nonce(rig, request)
    assert _approve(rig, "alice", other, signature) == (403, "approval_signature_invalid")


def test_approval__a_replayed_signature_does_not_refresh_the_approval(rig: Rig) -> None:
    """A stolen token re-sending an approval it saw counts only from when it was signed."""
    _, request = _held(rig)
    signature = _signature(rig, request)
    assert _approve(rig, "alice", request, signature) == (200, "None")
    first = [line for line in rig.lines() if line["event"] == "grant"][-1]["grant"]
    assert _approve(rig, "alice", request, signature) == (200, "None")
    again = [line for line in rig.lines() if line["event"] == "grant"][-1]["grant"]
    assert first["issued_at"] == again["issued_at"] == signature["signed_at"]  # type: ignore[index]


def test_a_bundle_without_pinned_keys_counts_no_elevation(
    rigs: StartRig, bundle_copy: Path
) -> None:
    manifest = json.loads((bundle_copy / MANIFEST).read_text(encoding="utf-8"))
    del manifest["engineer_keys"]
    (bundle_copy / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    rig = rigs(bundle=bundle_copy, pin=seal_bundle(bundle_copy, manifest["parameters"]))
    rig.clock(LATER)
    session = rig.session()
    assert rig.elevate()[1]["reason"] == "elevation_unsigned"  # no key to verify: no elevation
    status, reply = rig.tool(session, "delete_environment", PROD)
    assert (status, reply["reason"]) == (403, "policy_forbid")  # so nothing is even held
    # (an approval under such a bundle: tests/unit/gateway/test_approval_signature.py)


def test_approval__keys_swapped_in_the_manifest_break_the_pin(
    rigs: StartRig, bundle_copy: Path
) -> None:
    """Replacing carol's pinned key with one the attacker holds is a new bundle: under the old
    pin it is refused (R1 remains for whoever also changes the pin)."""
    manifest = json.loads((bundle_copy / MANIFEST).read_text(encoding="utf-8"))
    keys = manifest["engineer_keys"]["ed25519"]
    keys["alice"], keys["bob"] = keys["bob"], keys["alice"]
    (bundle_copy / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    rig = rigs(bundle=bundle_copy, pin=pin_of(DEMO_BUNDLE))
    assert rig.post("/sessions", {})[1]["reason"] == "bundle_invalid"


def test_approval__the_agent_is_still_refused_by_policy_first(rig: Rig) -> None:
    _, request = _held(rig)
    status, reason = _approve(rig, "agent", request, _signature(rig, request))
    assert (status, reason) == (403, "policy_forbid")


def test_pending__names_the_viewer_and_the_gateway_time(rig: Rig) -> None:
    rig.clock(LATER)
    _, request = _held(rig)
    status, body = rig.post("/pending", {"request_id": request}, actor="carol")
    assert status == 200
    assert (body["viewer"], body["gateway_time"]) == ("carol", LATER)


def _forged_evidence(tmp_path: Path, change: object) -> Path:
    evidence = tmp_path / "evidence"
    shutil.copytree(EVIDENCE, evidence)
    path = evidence / "ir" / "P2.json"
    rule = json.loads(path.read_text(encoding="utf-8"))
    change(rule["signoff"])  # type: ignore[operator]
    path.write_text(json.dumps(rule), encoding="utf-8")
    return evidence


@pytest.mark.parametrize(
    "change",
    [
        lambda s: s.update(signed_by="bob"),
        lambda s: s.update(signature=None),
        lambda s: s["signature"].update(value="AAAA"),
    ],
)
def test_audit__check_refuses_an_ir_sign_off_that_is_not_signed(
    rig: Rig, tmp_path: Path, change: object
) -> None:
    rig.session()
    with pytest.raises(AuditCheckInputError, match="P2"):
        check_log(rig.audit_path, KEY.encode(), DEMO_BUNDLE, _forged_evidence(tmp_path, change))


def test_signature_fields_of_the_grant_line(rig: Rig) -> None:
    _, request = _held(rig)
    signature = _signature(rig, request)
    _approve(rig, "alice", request, signature)
    grant = [line for line in rig.lines() if line["event"] == "grant"][-1]["grant"]
    recorded = grant["signature"]  # type: ignore[index]
    assert isinstance(recorded, Mapping)
    assert set(recorded) == {"alg", "key_id", "value", "signed_at", "requester", "nonce", "lab"}
    assert recorded["value"] == signature["value"]
