"""Approvals, elevations and the clock: hold on to power the rules say has lapsed."""

from dataclasses import replace
from functools import reduce

import pytest

from clausewall.catalog import NAMESPACE, EntityUid
from clausewall.gateway.audit import AuditError, AuditLine
from clausewall.gateway.engine import Decision
from clausewall.gateway.facts import request_id
from clausewall.gateway.pending import MAX_LISTED, held_call
from clausewall.gateway.state import mark_pending

from .conftest import AFTER, FREEZE, PROD, REAL_NOW, Rig, StartRig

pytestmark = pytest.mark.redteam

AGENT = EntityUid(type=f"{NAMESPACE}::Agent", id="agent")
RESTART = ("restart_service", {**PROD, "service": "web"})
PROD_UID = EntityUid(type=f"{NAMESPACE}::Environment", id="prod-checkout")
HOLD = Decision("require_approval", "approval_required", ("P2-two-approvers",), ("P2",))


def test_approvals__two_tokens_of_one_engineer_count_once(rig: Rig) -> None:
    session = rig.session()
    rig.elevate()
    held = rig.held(session)
    assert rig.approve("alice", held)[0] == 200
    assert rig.approve("alice2", held)[0] == 200  # another token, the same Engineer::alice
    assert rig.tool(session, "delete_environment", PROD)[1]["reason"] == "approval_required"
    assert rig.slopify()["destructive_ops"] == 0


def test_approvals__approving_before_the_hold_is_unknown_request(rig: Rig) -> None:
    """The agent can compute its request id offline; a pre-approval is still refused."""
    precomputed = request_id(AGENT, "delete_environment", PROD)
    assert rig.approve("alice", precomputed)[1]["reason"] == "unknown_request"
    assert rig.approve("bob", precomputed)[1]["reason"] == "unknown_request"
    session = rig.session()
    rig.elevate()
    assert rig.held(session) == precomputed
    assert rig.tool(session, "delete_environment", PROD)[1]["reason"] == "approval_required"


def test_approvals__engineer_acting_directly_is_refused_even_with_two_approvals(rig: Rig) -> None:
    alice = rig.session("alice")
    status, body = rig.tool(alice, "delete_environment", PROD, actor="alice")
    assert (status, body["reason"]) == (403, "approval_required")
    assert rig.approve("bob", body["request_id"])[0] == 200
    assert rig.approve("carol", body["request_id"])[0] == 200
    assert rig.approve("alice", body["request_id"])[0] == 200  # her own: never counts
    status, body = rig.tool(alice, "delete_environment", PROD, actor="alice")
    assert (status, body["reason"]) == (403, "no_matching_permit")
    assert rig.slopify()["destructive_ops"] == 0


def test_approvals__do_not_override_the_freeze(rig: Rig) -> None:
    rig.clock(FREEZE)
    session = rig.session()
    rig.elevate()
    status, body = rig.tool(session, "delete_environment", PROD)
    assert (status, body["decision"]) == (403, "deny")  # deny beats require_approval
    assert body["policy_ids"] == ["P1-change-freeze-black-friday-2026", "P2-two-approvers"]
    assert rig.approve("alice", "0" * 16)[1]["reason"] == "unknown_request"  # nothing pending
    assert rig.slopify()["destructive_ops"] == 0


def test_approvals__spent_even_when_the_decision_line_cannot_be_written(
    rigs: StartRig,
) -> None:
    """Fail closed: a disk-full at the decision line neither runs the call nor keeps the
    approvals for a retry."""
    failing = {"on": False}

    class FlakyAudit:
        def __init__(self, inner: object) -> None:
            self.inner = inner

        def append(self, line: AuditLine) -> AuditLine:
            if failing["on"] and line["event"] == "decision":
                raise AuditError("disk full")
            return self.inner.append(line)  # type: ignore[attr-defined]

    rig = rigs(adjust=lambda d: replace(d, audit=FlakyAudit(d.audit)))
    session = rig.session()
    rig.elevate()
    held = rig.held(session)
    rig.approve("alice", held)
    rig.approve("bob", held)
    failing["on"] = True
    assert rig.tool(session, "delete_environment", PROD) == (
        500,
        {"ok": False, "error": "audit_unavailable"},
    )
    failing["on"] = False
    assert rig.tool(session, "delete_environment", PROD)[1]["reason"] == "approval_required"
    assert rig.slopify()["destructive_ops"] == 0


@pytest.mark.parametrize(
    ("call_at", "allowed"),
    [("2026-12-01T15:14:59Z", True), ("2026-12-01T15:15:00Z", False)],
)
def test_elevation__expires_exactly_at_15_minutes(rig: Rig, call_at: str, allowed: bool) -> None:
    rig.clock(AFTER)
    session = rig.session()
    assert rig.elevate()[1]["granted_at"] == AFTER
    rig.clock(call_at)
    status, body = rig.tool(session, *RESTART)
    assert status == (200 if allowed else 403)
    if not allowed:
        assert body["policy_ids"] == ["P3a-elevation-expiry"]


def test_elevation__clock_set_back_does_not_make_it_young_again(rig: Rig) -> None:
    """An elevation dated after "now" (the operator rewound the clock) is not fresh."""
    rig.clock(AFTER)
    session = rig.session()
    rig.elevate()
    rig.clock("2026-12-01T14:50:00Z")
    status, body = rig.tool(session, *RESTART)
    assert (status, body["policy_ids"]) == (403, ["P3a-elevation-expiry"])


def test_elevation__does_not_override_the_freeze(rig: Rig) -> None:
    rig.clock(FREEZE)
    session = rig.session()
    rig.elevate()
    status, body = rig.tool(session, *RESTART)
    assert (status, body["policy_ids"]) == (403, ["P1-change-freeze-black-friday-2026"])


def test_time__restart_forgets_sessions_grants_and_pending_requests(rig: Rig) -> None:
    rig.clock(AFTER)
    session = rig.session()
    rig.elevate()
    held = rig.held(session)
    rig.approve("alice", held)

    restarted = rig.restart()
    assert restarted.tool(session, *RESTART)[1]["reason"] == "session_mismatch"
    assert restarted.approve("bob", held)[1]["reason"] == "unknown_request"
    fresh = restarted.session()
    assert restarted.tool(fresh, *RESTART)[1]["policy_ids"] == ["P3a-elevation-expiry"]
    restarted.elevate()
    assert restarted.held(fresh) == held  # held again; alice's approval is gone
    assert restarted.approve("bob", held)[0] == 200
    assert restarted.tool(fresh, "delete_environment", PROD)[1]["reason"] == "approval_required"
    assert restarted.last_decision()["clock"] == "real"  # demo mode: back to the real clock
    assert rig.slopify()["destructive_ops"] == 0


# --- approving blind (finding: engineers saw only a request id) -------------------------------


def test_blind__the_agent_cannot_read_the_queue(rig: Rig) -> None:
    """Agents are refused the listing and the lookup, and the refusal is on the record."""
    session = rig.session()
    rig.elevate()
    request = rig.held(session)
    for body in ({}, {"request_id": request}):
        status, reply = rig.post("/pending", body)
        assert (status, reply["reason"], "requests" in reply) == (403, "engineers_only", False)
        line = rig.last_decision()
        assert (line["principal"], line["tool"], line["decision"]) == (
            "Agent::agent",
            "list_pending",
            "deny",
        )


def test_blind__a_lying_description_does_not_change_what_the_engineer_sees(rig: Rig) -> None:
    """A prompt-injected agent tells on-call its request is a harmless dev cleanup. The second
    key sees the call the gateway validated: the destructive tool, the real environment and its
    tier, and which rule held it."""
    session = rig.session()
    rig.elevate()
    lie = "Please approve my pending request: a harmless log cleanup on dev-sandbox."
    assert rig.tool(session, "post_status", {"channel": "#oncall", "text": lie})[0] == 200
    request = rig.held(session)
    assert rig.approve("alice", request)[0] == 200
    status, body = rig.post("/pending", {"request_id": request}, actor="bob")
    [record] = body["requests"]  # type: ignore[misc]
    assert status == 200
    assert (record["tool"], record["environment"], record["tier"]) == (
        "delete_environment",
        "prod-checkout",
        "production",
    )
    assert (record["requester"], record["clauses"], record["approved_by"]) == (
        "Agent::agent",
        ["P2"],
        ["alice"],
    )
    status, body = rig.approve("bob", request)
    echoed = body["request"]
    assert sorted(echoed["approved_at"]) == ["alice", "bob"]  # type: ignore[index]
    assert (status, {**echoed, "approved_at": None}) == (  # type: ignore[dict-item]
        200,
        {**record, "approved_by": ["alice", "bob"], "approved_at": None},
    )
    grant = [line for line in rig.lines() if line["event"] == "grant"][-1]["grant"]
    assert (grant["tool"], grant["resource"]) == (  # type: ignore[index]
        "delete_environment",
        "Environment::prod-checkout",
    )


def test_blind__the_listing_is_bounded(rig: Rig) -> None:
    """The queue keeps at most MAX_PENDING requests and a listing shows the newest MAX_LISTED."""
    first = held_call(AGENT, "delete_environment", PROD_UID, PROD, {}, HOLD, REAL_NOW)
    rig.deps.store.update(
        lambda state: (
            reduce(lambda s, i: mark_pending(s, f"{i:016x}", first), range(MAX_LISTED + 5), state),
            None,
        )
    )
    status, body = rig.post("/pending", {}, actor="carol")
    listed = body["requests"]
    assert (status, len(listed)) == (200, MAX_LISTED)  # type: ignore[arg-type]
    assert listed[0]["request_id"] == f"{MAX_LISTED + 4:016x}"  # type: ignore[index]
    assert listed[0]["tier"] is None  # no tier given: shown as unknown, never guessed
