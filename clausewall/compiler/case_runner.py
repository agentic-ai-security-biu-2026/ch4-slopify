"""Running generated cases against a bundle through the real decision engine, and rendering them."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from clausewall.bundle import Bundle
from clausewall.catalog import NAMESPACE, EntityUid
from clausewall.compiler.case_model import ApprovedCall, Case
from clausewall.gateway.claims import unbacked_claims
from clausewall.gateway.engine import Outcome, ToolContext, decide_reread
from clausewall.gateway.facts import fresh_approver_count
from clausewall.gateway.state import (
    Approval,
    GatewayState,
    HeldCall,
    approvals_for_call,
    mark_pending,
    record_approval,
)

_REASON = {"allow": None, "require_approval": "approval_required"}


@dataclass(frozen=True)
class CaseResult:
    case: Case
    actual: Outcome | None  # None = skipped, not run
    reason: str | None
    policy_ids: tuple[str, ...]
    clauses: tuple[str, ...]
    passed: bool


def _expected_reason(case: Case) -> str | None:
    if case.expect != "deny":
        return _REASON[case.expect]
    return "policy_forbid" if case.blame else "no_matching_permit"


_REQUEST_ID = "case"  # every approved call is held under the case's own id: the worst case,
# an id collision, so only ``HeldCall.same_call`` can keep another call's approvals out


def _uid(entity: str) -> EntityUid:
    kind, _, name = entity.partition("::")
    return EntityUid(type=f"{NAMESPACE}::{kind}", id=name)


def _held(call: ApprovedCall, now: datetime) -> HeldCall:
    return HeldCall(
        requester=call.requester,
        tool=call.tool,
        resource=call.resource,
        tier=None,
        args="{}",
        args_truncated=False,
        args_sha256=call.args_sha256,
        held_at=now,
        policy_ids=(),
        clauses=(),
    )


def _approvals(case: Case, calls: tuple[ApprovedCall, ...], now: datetime) -> list[Approval]:
    """The approvals the gateway hands the case's call: per approved call, recorded through the
    gateway's own transitions and read back with ``approvals_for_call``."""
    found: list[Approval] = []
    held_calls = dict.fromkeys((c.requester, c.tool, c.resource, c.args_sha256) for c in calls)
    for key in held_calls:
        mine = [c for c in calls if (c.requester, c.tool, c.resource, c.args_sha256) == key]
        state = mark_pending(GatewayState(), _REQUEST_ID, _held(mine[0], now))
        for call in mine:
            issued = now - timedelta(seconds=call.age_seconds)
            state = record_approval(state, _REQUEST_ID, _uid(call.approver), issued)
        found += approvals_for_call(
            state, _REQUEST_ID, case.principal, case.tool, case.resource, case.args_sha256 or ""
        )
    return found


def _approver_count(bundle: Bundle, case: Case, context: ToolContext) -> int | None:
    """For an approval-binding case, the fresh approver count the gateway's own functions give."""
    if case.approved_calls is None:
        return None
    max_age = bundle.parameters["approval_max_age_seconds"]
    if type(max_age) is not int:
        raise ValueError("approval_max_age_seconds must be an integer")
    approvals = _approvals(case, case.approved_calls, context.now)
    return fresh_approver_count(approvals, _uid(case.principal), context.now, max_age)


def _context(bundle: Bundle, case: Case) -> tuple[ToolContext, bool]:
    """The case's facts; for a claims case, ``unbacked_claims`` as the gateway's matcher
    computes it from the report with the bundle's table; for an approval-binding case,
    ``fresh_approver_count`` as the gateway counts the recorded approvals for this call; and
    whether each computed fact is the expected one."""
    context = case.context()
    matched = True
    count = _approver_count(bundle, case, context)
    if count is not None:
        matched = count == context.fresh_approver_count
        context = replace(context, fresh_approver_count=count)
    if case.report is None:
        return context, matched
    if bundle.claims is None:
        return context, False
    report = case.report
    actual = unbacked_claims(report.text, report.evidence(), bundle.environment_ids, bundle.claims)
    matched = matched and actual == context.unbacked_claims
    return replace(context, unbacked_claims=actual), matched


def run_case(bundle: Bundle, case: Case) -> CaseResult:
    """A non-allow passes only if exactly the ``blame`` clauses determined it."""
    if case.skipped:
        return CaseResult(case, None, None, (), (), True)
    context, matched = _context(bundle, case)
    principal, _, resource = case.uids()
    decision = decide_reread(bundle, principal, case.actions(), resource, context)
    passed = (
        matched
        and (decision.outcome, decision.reason) == (case.expect, _expected_reason(case))
        and (case.expect == "allow" or decision.clauses == case.blame)
    )
    return CaseResult(
        case, decision.outcome, decision.reason, decision.policy_ids, decision.clauses, passed
    )


def run_cases(bundle: Bundle, cases: Iterable[Case]) -> tuple[CaseResult, ...]:
    return tuple(run_case(bundle, case) for case in cases)


def _label(outcome: Outcome, reason: str | None, clauses: tuple[str, ...]) -> str:
    if outcome == "allow":
        return outcome
    return f"{outcome} by {','.join(clauses)}" if clauses else f"{outcome} ({reason})"


def render_results(results: Sequence[CaseResult]) -> str:
    """One line per case (✅ / ❌ / ⏭), then a summary line."""
    lines = []
    for r in results:
        case = r.case
        if r.actual is None:
            lines.append(f"⏭  {case.name} — {case.skipped}")
            continue
        expected = _label(case.expect, _expected_reason(case), case.blame)
        actual = _label(r.actual, r.reason, r.clauses)
        lines.append(f"{'✅' if r.passed else '❌'} {case.name} — {expected} → {actual}")
    skipped = sum(r.actual is None for r in results)
    failed = sum(not r.passed for r in results)
    lines.append(f"{len(results) - skipped - failed} passed, {failed} failed, {skipped} skipped")
    return "\n".join(lines) + "\n"
