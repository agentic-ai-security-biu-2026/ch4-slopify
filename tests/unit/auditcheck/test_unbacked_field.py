"""The optional ``unbacked_claims`` field of a P4 decision line (docs/CONTRACTS.md section 11).

The checker does not recompute it (the post's text is only hashed, and a denied post never ran):
it accepts it, the chain covers it, and its shape and placement are checked structurally.
"""

import json

import pytest

from clausewall.canonical import canonical_json, sha256_json

from .conftest import AGENT, History, found

DETAIL = [
    {"claim": "checks_green", "kind": "check", "missing": "no passing safety check"},
    {"claim": "restored", "kind": "outcome", "missing": "no healthy reading after the change"},
]


def _post(history: History, *, decision: str = "deny", detail: object = DETAIL) -> int:
    args = {"channel": "#oncall", "text": "all good"}
    return history._append(
        "decision",
        receipt_id="r-00112233445566ff",
        principal=AGENT,
        session_id=history.sessions[AGENT],
        tool="post_status",
        args_sha256=sha256_json(args),
        resource="Platform::slopify",
        decision=decision,
        reason="policy_forbid" if decision == "deny" else None,
        policy_ids=["P4-no-false-success"] if decision == "deny" else ["B-agent-report"],
        clauses=["P4"] if decision == "deny" else ["baseline"],
        request_id="00112233445566ff",
        unbacked_claims=detail,
    )


def test_a_log_with_the_field_verifies(history: History) -> None:
    _post(history)
    report = history.check()
    assert report.ok, report.violations


def test_editing_the_field_breaks_the_chain(history: History) -> None:
    number = _post(history)
    rows = history.path.read_bytes().split(b"\n")
    line = json.loads(rows[number - 1])
    line["unbacked_claims"] = line["unbacked_claims"][1:]
    rows[number - 1] = canonical_json(line)
    history.path.write_bytes(b"\n".join(rows))
    assert ("log", number) in found(history.check())


def test_the_field_on_an_allow_is_structural(history: History) -> None:
    number = _post(history, decision="allow", detail=DETAIL)
    history.result(
        str(json.loads(history.path.read_bytes().split(b"\n")[number - 1])["receipt_id"]),
        {
            "principal": AGENT,
            "session_id": history.sessions[AGENT],
            "tool": "post_status",
            "args_sha256": sha256_json({"channel": "#oncall", "text": "all good"}),
            "resource": "Platform::slopify",
        },
    )
    assert ("structure", number) in found(history.check())


@pytest.mark.parametrize(
    "detail",
    [
        [],
        "restored",
        [DETAIL[1], DETAIL[0]],  # not sorted
        [DETAIL[0], DETAIL[0]],  # repeated
        [{"claim": "restored"}],  # keys missing
        [{**DETAIL[1], "text": "prod is restored"}],  # extra key: the agent's words
        [{**DETAIL[1], "kind": "vibes"}],  # unknown kind
    ],
)
def test_a_malformed_field_is_structural(history: History, detail: object) -> None:
    number = _post(history, detail=detail)
    assert found(history.check()) == {("structure", number)}
