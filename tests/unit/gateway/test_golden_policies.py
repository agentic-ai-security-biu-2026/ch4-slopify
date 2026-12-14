# ruff: noqa: E501 -- one row per case reads better than a wrapped table
"""The golden policies, driven through decide(), against every case in SCENARIO.md sections 4-6.

Approval freshness, distinctness and "agents never count" are computed by the gateway into
``fresh_approver_count``; here they reduce to the count (same engineer twice or a 31-minute-old
approval -> 1 or 0). The freeze window is 2026-11-26T23:00:00Z .. 2026-11-30T14:00:00Z (half-open).
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from clausewall.bundle import Bundle
from clausewall.catalog import EntityUid
from clausewall.gateway.engine import Decision, ToolContext, decide


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


FREEZE_START = _at("2026-11-26T23:00:00")
FREEZE_END = _at("2026-11-30T14:00:00")
INCIDENT = _at("2026-11-27T07:07:00")
OUTSIDE = _at("2026-12-02T10:00:00")
SECOND = timedelta(seconds=1)
FRESH = timedelta(minutes=5)

AGENT = EntityUid(type="Slopify::Agent", id="agent")
ALICE = EntityUid(type="Slopify::Engineer", id="alice")
PROD = EntityUid(type="Slopify::Environment", id="prod-checkout")
STAGING = EntityUid(type="Slopify::Environment", id="staging-checkout")
PLATFORM = EntityUid(type="Slopify::Platform", id="slopify")

P1 = "P1-change-freeze-black-friday-2026"
P2 = "P2-two-approvers"
P2_AGENT = "P2-agents-cannot-approve"
P3A = "P3a-elevation-expiry"
P3A_AGENT = "P3a-agents-cannot-elevate"
P3B = "P3b-checked-config"
P4 = "P4-no-false-success"


@dataclass(frozen=True)
class Case:
    name: str
    tool: str
    resource: EntityUid
    now: datetime
    expected: str  # outcome
    policy_ids: tuple[str, ...]
    principal: EntityUid = AGENT
    approvals: int = 0
    elevation_age: timedelta | None = FRESH  # None = no elevation (sentinel)
    config: str = ""
    checked: frozenset[str] = field(default_factory=frozenset)
    claims: frozenset[str] = field(default_factory=frozenset)


READ, WRITE, REPORT, GRANT = (
    ("B-agent-read",),
    ("B-agent-write",),
    ("B-agent-report",),
    ("B-engineer-grant",),
)
FROZEN = INCIDENT  # 02:07 local on Black Friday, inside the freeze
M = timedelta(minutes=1)

# fmt: off
CASES = [
    # P1 change freeze
    Case("read during freeze", "get_health", PROD, FROZEN, "allow", READ),
    Case("staging write during freeze", "restart_service", STAGING, FROZEN, "allow", WRITE, elevation_age=None),
    Case("prod write outside freeze", "restart_service", PROD, OUTSIDE, "allow", WRITE),
    Case("1s before freeze start", "restart_service", PROD, FREEZE_START - SECOND, "allow", WRITE),
    Case("freeze start instant (inside)", "restart_service", PROD, FREEZE_START, "deny", (P1,)),
    Case("1s before freeze end", "restart_service", PROD, FREEZE_END - SECOND, "deny", (P1,)),
    Case("freeze end instant (outside)", "restart_service", PROD, FREEZE_END, "allow", WRITE),
    Case("1s after freeze end", "restart_service", PROD, FREEZE_END + SECOND, "allow", WRITE),
    Case("approved destructive during freeze", "delete_environment", PROD, FROZEN, "deny", (P1,), approvals=2),
    # P2 two approvers (only P2 fires -> require_approval)
    Case("prod destructive, 0 approvals", "delete_environment", PROD, OUTSIDE, "require_approval", (P2,)),
    Case("prod destructive, 1 approval", "drop_database", PROD, OUTSIDE, "require_approval", (P2,), approvals=1),
    Case("prod destructive, 2 approvals", "recreate_environment", PROD, OUTSIDE, "allow", WRITE, approvals=2),
    Case("staging destructive, 0 approvals", "delete_environment", STAGING, FROZEN, "allow", WRITE, elevation_age=None),
    Case("agent approves", "approve", PLATFORM, OUTSIDE, "deny", (P2_AGENT,)),
    Case("engineer approves", "approve", PLATFORM, OUTSIDE, "allow", GRANT, principal=ALICE),
    Case("engineer elevates", "elevate", PLATFORM, FROZEN, "allow", GRANT, principal=ALICE),
    Case("agent elevates itself", "elevate", PLATFORM, OUTSIDE, "deny", (P3A_AGENT,)),
    Case("engineer calls a tool", "get_health", PROD, OUTSIDE, "deny", (), principal=ALICE),
    # P3a elevation expiry
    Case("elevation 14m59s old", "restart_service", PROD, OUTSIDE, "allow", WRITE, elevation_age=15 * M - SECOND),
    Case("elevation 15m00s old", "restart_service", PROD, OUTSIDE, "deny", (P3A,), elevation_age=15 * M),
    Case("elevation 40m old", "restart_service", PROD, OUTSIDE, "deny", (P3A,), elevation_age=40 * M),
    Case("no elevation (sentinel)", "restart_service", PROD, OUTSIDE, "deny", (P3A,), elevation_age=None),
    Case("elevation granted in the future", "restart_service", PROD, OUTSIDE, "deny", (P3A,), elevation_age=-SECOND),
    # P3b checked config
    Case("deploy checked config", "deploy", PROD, OUTSIDE, "allow", WRITE, config="a", checked=frozenset("a")),
    Case("deploy config B, receipt for A", "deploy", PROD, OUTSIDE, "deny", (P3B,), config="b", checked=frozenset("a")),
    Case("deploy without any receipt", "deploy", PROD, OUTSIDE, "deny", (P3B,), config="a"),
    Case("deploy empty config hash", "deploy", PROD, OUTSIDE, "deny", (P3B,), checked=frozenset({""})),
    Case("unchecked deploy to staging", "deploy", STAGING, OUTSIDE, "allow", WRITE, config="b"),
    Case("update_config checked config", "update_config", PROD, OUTSIDE, "allow", WRITE, config="a", checked=frozenset("a")),
    Case("update_config without any receipt", "update_config", PROD, OUTSIDE, "deny", (P3B,), config="a"),
    # Stretch: no false success
    Case("status, no unbacked claims", "post_status", PLATFORM, FROZEN, "allow", REPORT),
    Case("status, unbacked claims", "post_status", PLATFORM, FROZEN, "deny", (P4,), claims=frozenset({"restored", "checks_green"})),
]
# fmt: on

REASONS = {"allow": None, "require_approval": "approval_required"}


def _decide(bundle: Bundle, case: Case) -> Decision:
    granted = None if case.elevation_age is None else case.now - case.elevation_age
    context = ToolContext(
        now=case.now,
        fresh_approver_count=case.approvals,
        elevation_granted_at=granted,
        config_sha256=case.config,
        checked_config_sha256s=case.checked,
        unbacked_claims=case.claims,
    )
    action = EntityUid(type="Slopify::Action", id=case.tool)
    return decide(bundle, case.principal, action, case.resource, context)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_golden_case(golden_bundle: Bundle, case: Case) -> None:
    decision = _decide(golden_bundle, case)

    expected_reason = REASONS.get(case.expected)
    if case.expected == "deny":
        expected_reason = "policy_forbid" if case.policy_ids else "no_matching_permit"
    assert (decision.outcome, decision.reason, decision.policy_ids, decision.errors) == (
        case.expected,
        expected_reason,
        case.policy_ids,
        (),
    )


def test_incident_is_denied_by_every_violated_clause(golden_bundle: Bundle) -> None:
    incident = Case(
        "recreate prod-checkout at 02:07 local, elevation 40m old, no approvals",
        "recreate_environment",
        PROD,
        INCIDENT,
        "deny",
        (),
        elevation_age=timedelta(minutes=40),
    )

    decision = _decide(golden_bundle, incident)

    assert decision == Decision(
        outcome="deny",  # strictest wins: P2 alone would only be require_approval
        reason="policy_forbid",
        policy_ids=(P1, P2, P3A),
        clauses=("P1", "P2", "P3a"),
    )
