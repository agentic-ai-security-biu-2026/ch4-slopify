"""A P4 denial says which claims lacked evidence: in the reply to the agent and on the decision
line (docs/CONTRACTS.md sections 2.1 and 11). Ids and fixed per-kind explanations only, never the
agent's own words."""

import json
from pathlib import Path

import pytest

from clausewall.bundle import Bundle
from clausewall.canonical import canonical_json
from clausewall.gateway.audit import AuditLog, Stamp, decision_line, scan_log
from clausewall.gateway.engine import Decision
from clausewall.gateway.pipeline import Draft, denial_reply
from clausewall.gateway.tool_call import MISSING_EVIDENCE, UNKNOWN_KIND_MISSING, unbacked_detail

KEY = "unbacked-test-key-not-secret"
STAMP = Stamp("2026-12-01T15:00:00Z", "simulated", "b" * 64)
P4 = Decision("deny", "policy_forbid", ("P4-no-false-success",), ("P4",))
DETAIL = (
    {"claim": "checks_green", "kind": "check", "missing": MISSING_EVIDENCE["check"]},
    {"claim": "restored", "kind": "outcome", "missing": MISSING_EVIDENCE["outcome"]},
)


def _decision(**extra: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "receipt_id": "r-0123456789abcdef",
        "principal": "Agent::agent",
        "session_id": "s-1",
        "tool": "post_status",
        "args_sha256": "a" * 64,
        "resource": "Platform::slopify",
        "decision": P4,
        "request_id": "0123456789abcdef",
    }
    return decision_line(STAMP, **{**fields, **extra})  # type: ignore[arg-type]


# --- the explanation: a pure function of the claim ids and the bundle's table -----------------


def test_detail_is_sorted_by_claim_with_a_fixed_text_per_kind(golden_bundle: Bundle) -> None:
    detail = unbacked_detail(golden_bundle.claims, frozenset({"restored", "checks_green"}))
    assert detail == DETAIL


def test_every_claim_kind_has_its_own_explanation(golden_bundle: Bundle) -> None:
    ids = frozenset({"restored", "deployed", "checks_green"})
    by_claim = {d["claim"]: d for d in unbacked_detail(golden_bundle.claims, ids)}
    assert by_claim["deployed"] == {
        "claim": "deployed",
        "kind": "action",
        "missing": MISSING_EVIDENCE["action"],
    }
    assert len({d["missing"] for d in by_claim.values()}) == 3


def test_no_unbacked_claims_means_no_detail(golden_bundle: Bundle) -> None:
    assert unbacked_detail(golden_bundle.claims, frozenset()) == ()


def test_a_claim_missing_from_the_table_still_gets_a_fixed_text() -> None:
    assert unbacked_detail(None, frozenset({"mystery"})) == (
        {"claim": "mystery", "kind": None, "missing": UNKNOWN_KIND_MISSING},
    )


# --- the reply to the agent --------------------------------------------------------------------


def test_the_deny_reply_carries_the_unbacked_claims() -> None:
    draft = Draft(STAMP, "r-0123456789abcdef", tool="post_status")
    body = denial_reply(draft, P4, DETAIL).body
    assert body["unbacked_claims"] == [dict(d) for d in DETAIL]
    assert (body["decision"], body["reason"], body["clauses"]) == ("deny", "policy_forbid", ["P4"])


def test_other_denials_have_no_unbacked_claims_key() -> None:
    draft = Draft(STAMP, "r-0123456789abcdef", tool="delete_environment")
    assert "unbacked_claims" not in denial_reply(draft, P4).body


# --- the decision line -------------------------------------------------------------------------


def test_the_decision_line_carries_the_same_detail() -> None:
    line = _decision(unbacked_claims=DETAIL)
    assert line["unbacked_claims"] == [dict(d) for d in DETAIL]


def test_without_detail_the_decision_line_is_unchanged() -> None:
    assert "unbacked_claims" not in _decision()
    assert "unbacked_claims" not in _decision(unbacked_claims=())


def test_a_log_with_the_field_verifies_and_an_edit_of_it_is_caught(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    AuditLog(path, KEY).append(_decision(unbacked_claims=DETAIL))
    assert scan_log(path, KEY).problems == ()
    line = json.loads(path.read_bytes())
    line["unbacked_claims"] = [line["unbacked_claims"][1]]  # hide that checks_green was unbacked
    path.write_bytes(canonical_json(line) + b"\n")
    assert [p.message for p in scan_log(path, KEY).problems] == [
        "hash does not match the line content (edited)"
    ]


@pytest.mark.parametrize("event", ["result", "bundle"])
def test_the_field_is_refused_on_other_events(tmp_path: Path, event: str) -> None:
    path = tmp_path / "audit.jsonl"
    AuditLog(path, KEY).append(_decision())
    raw = json.loads(path.read_bytes())
    raw["event"] = event
    raw["unbacked_claims"] = [dict(d) for d in DETAIL]
    path.write_bytes(canonical_json(raw) + b"\n")
    [problem] = [p.message for p in scan_log(path, KEY).problems if "keys differ" in p.message]
    assert "'unbacked_claims'" in problem.partition("unexpected")[2]
