"""The checker's own Ed25519 code (``clausewall.auditcheck.ed25519``) and the signer's
(``clausewall.signing``, ``clausewall.compiler.statement``) are two implementations of
CONTRACTS.md: they must agree on every recorded payload, and disagree with neither on a forgery."""

import json
from collections.abc import Mapping

import pytest

from clausewall.auditcheck import ed25519 as mine
from clausewall.canonical import canonical_json
from clausewall.compiler.backtranslate import runbook_name
from clausewall.compiler.ir import Signoff, load_rule
from clausewall.compiler.statement import payload_for
from clausewall.signing import (
    approval_payload,
    elevation_payload,
    key_id,
    keys_from_manifest,
    verify,
)

from .conftest import AGENT, ALICE, BOB, BUNDLE, EVIDENCE, PIN, PROD, History

MANIFEST = json.loads((BUNDLE / "manifest.json").read_text(encoding="utf-8"))
THEIRS = keys_from_manifest(MANIFEST)
OURS = mine.pinned_keys(MANIFEST)


def test_both_read_the_same_pinned_keys() -> None:
    assert THEIRS is not None and OURS is not None
    assert (OURS.lab, dict(OURS.keys)) == (THEIRS.lab, dict(THEIRS.keys))
    assert mine.pinned_keys({}) is None
    for public in OURS.keys.values():
        assert mine.key_name(public) == key_id(public)


@pytest.mark.parametrize(
    "entry",
    [
        {"lab": True},
        {"lab": "yes", "ed25519": {"a": "AAAA"}},
        {"lab": True, "ed25519": {"a": "%%%"}},
        {"lab": True, "ed25519": {"a": "AAAA"}},  # 3 bytes, not 32
    ],
)
def test_a_malformed_key_entry_is_refused(entry: object) -> None:
    with pytest.raises(mine.PinnedKeyError):
        mine.pinned_keys({"engineer_keys": entry})


def _both(
    signer: str, theirs: Mapping[str, object], ours: Mapping[str, object], sig: object
) -> tuple[bool, bool]:
    """(the signer's verify accepts, the checker's verify accepts), over the same bytes."""
    assert THEIRS is not None and OURS is not None
    assert canonical_json(dict(theirs)) == mine.canonical(dict(ours))  # the same bytes signed
    return verify(THEIRS, signer, theirs, sig) is None, mine.verify(OURS, signer, ours, sig) is None


def test_they_agree_on_every_signed_sign_off_in_the_evidence() -> None:
    rules = [load_rule(path) for path in sorted((EVIDENCE / "ir").glob("*.json"))]
    signed = [r for r in rules if isinstance(r.signoff, Signoff) and r.signoff.signature]
    assert signed
    for rule in signed:
        signoff = rule.signoff
        assert isinstance(signoff, Signoff) and signoff.signature and signoff.statement_sha256
        theirs = payload_for(rule, signoff, signoff.statement_sha256)
        ours = mine.signoff_payload(
            clause_id=rule.clause_id,
            file=runbook_name(rule.source.file),
            line=rule.source.line,
            source_sha256=rule.source.sha256,
            statement_sha256=signoff.statement_sha256,
            status=signoff.status,
            signed_by=signoff.signed_by,
            signed_at=signoff.signed_at,
        )
        sig = signoff.signature.model_dump()
        assert _both(signoff.signed_by, theirs, ours, sig) == (True, True)
        forged = {**sig, "value": sig["value"][:-4] + "AAA="}
        assert _both(signoff.signed_by, theirs, ours, forged) == (False, False)
        other = "bob" if signoff.signed_by != "bob" else "alice"
        assert _both(other, theirs, ours, sig) == (False, False)


def _grants(history: History) -> list[tuple[str, dict[str, object]]]:
    lines = [json.loads(raw) for raw in history.path.read_text(encoding="utf-8").splitlines()]
    return [(str(line["principal"]), line["grant"]) for line in lines if line["event"] == "grant"]


def test_they_agree_on_recorded_approval_and_elevation_grant_lines(history: History) -> None:
    history.elevate()
    history.elevate(by=BOB)
    history.call("delete_environment", PROD, decision="require_approval")
    request = history.request_id("delete_environment", PROD)
    history.approve(ALICE, request, "delete_environment", PROD)
    history.approve(BOB, request, "delete_environment", PROD)
    grants = _grants(history)
    assert {g["type"] for _, g in grants} == {"elevation", "approval"}
    for principal, grant in grants:
        sig = grant["signature"]
        assert isinstance(sig, dict)
        engineer = principal.partition("::")[2]
        if grant["type"] == "approval":
            theirs = approval_payload(
                request_id=str(grant["request_id"]),
                approver=str(grant["approver"]),
                requester=AGENT,
                tool=str(grant["tool"]),
                resource=str(grant["resource"]),
                args_sha256=str(grant["args_sha256"]),
                evaluated_as=None,
                nonce=str(sig["nonce"]),
                bundle_sha256=PIN,
                signed_at=str(sig["signed_at"]),
            )
            ours = mine.approval_payload(grant, sig, PIN)
        else:
            theirs = elevation_payload(
                agent=str(grant["agent"]),
                session_id=str(grant["session_id"]),
                engineer=engineer,
                bundle_sha256=PIN,
                signed_at=str(sig["signed_at"]),
            )
            ours = mine.elevation_payload(grant, engineer, sig, PIN)
        assert theirs == ours
        assert _both(engineer, theirs, ours, sig) == (True, True)
        for field in ("signed_at", "bundle_sha256"):
            changed = {**theirs, field: "x"}
            assert _both(engineer, changed, {**ours, field: "x"}, sig) == (False, False)
        assert _both(engineer, theirs, ours, {**sig, "key_id": "ed25519:0"}) == (False, False)
        assert _both(engineer, theirs, ours, {**sig, "alg": "rsa"}) == (False, False)


def _entry(**extra: object) -> dict[str, object]:
    assert OURS is not None
    return {"lab": True, "ed25519": dict(MANIFEST["engineer_keys"]["ed25519"]), **extra}


def test_an_extra_key_in_the_manifest_entry_is_refused() -> None:
    """Mutation E5 (council round 8): ``set(entry) != {"lab", ALG}`` let extra keys through
    unnoticed by the suite. Exactly those two, nothing added."""
    assert mine.pinned_keys({"engineer_keys": _entry()}) is not None
    with pytest.raises(mine.PinnedKeyError, match="must hold exactly"):
        mine.pinned_keys({"engineer_keys": _entry(rsa={})})


def test_two_engineers_sharing_one_key_is_refused() -> None:
    """Mutation E1 (council round 8): one key for two names would let either sign as the other
    (an approval by "two engineers" made by one)."""
    entry = _entry()
    table = entry["ed25519"]
    assert isinstance(table, dict)
    table["bob"] = table["alice"]
    with pytest.raises(mine.PinnedKeyError, match="two engineers share one key"):
        mine.pinned_keys({"engineer_keys": entry})
