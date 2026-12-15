"""Re-derive each runbook rule (IR, docs/CONTRACTS.md sections 5 and 8) for one allowed call.

Scope comes from the IR: who (agent, engineer, anyone), which actions (catalog groups or tools,
expanded through the group hierarchy), where (environment tiers or any resource). The condition
comes from the IR kind and its parameters, judged on the facts ``timeline.py`` rebuilt from the
log, at the time the call's own decision line records, or the later time the rest of the log
shows it cannot have begun before (``Call.began``).
"""

from collections.abc import Iterator

from clausewall.canonical import utc_text
from clausewall.compiler.ir import (
    AnyRule,
    ApprovalRule,
    ElevationRule,
    EvidenceRule,
    ProhibitionRule,
    WindowRule,
)

from .model import Violation, entity_type
from .policy import Policy
from .timeline import Call, fresh_approvers, is_fresh

_ROLES = {"agent": "Agent", "engineer": "Engineer"}
CONFIG_EVIDENCE = "config_passed_safety_checks"
CLAIMS_EVIDENCE = "claims_backed_by_receipts"


def _tools(rule: AnyRule, policy: Policy) -> frozenset[str]:
    catalog = policy.catalog
    return frozenset(
        name
        for name, tool in catalog.tools.items()
        if name in rule.actions or catalog.group_closure(tool.group) & set(rule.actions)
    )


def applies(rule: AnyRule, call: Call, policy: Policy) -> bool:
    """Whether the call is in the rule's scope: principal, action and resource."""
    if rule.principal != "anyone" and entity_type(call.principal) != _ROLES[rule.principal]:
        return False
    # a call re-read as another tool is decided against both (CONTRACTS.md 6.1)
    if _tools(rule, policy).isdisjoint({call.tool, call.policy_tool}):
        return False
    if rule.resource == "any":
        return True
    env = call.environment
    return env is not None and policy.tiers.get(env) in rule.resource.tiers


def _when(call: Call) -> str:
    """The line's own time, and the later one the log proves when there is one."""
    began = call.began
    if began is None or began == call.entry.at:
        return f"at {call.entry.get('ts')}"
    return (
        f"at {call.entry.get('ts')} by its own line, but by the log it began no earlier than "
        f"{utc_text(began)}"
    )


def _window(rule: WindowRule, call: Call, policy: Policy) -> Iterator[str]:
    moments = [at for at in (call.entry.at, call.began) if at is not None]
    for window_id, start, end in policy.windows.get(rule.clause_id, ()):
        if any(start <= at < end for at in moments):
            yield f"{call.tool} on {call.resource} {_when(call)}, inside {window_id}"


def _approval(rule: ApprovalRule, call: Call, policy: Policy) -> Iterator[str]:
    counted = fresh_approvers(call, policy, rule.max_age.seconds)
    if rule.approvers.role == "agent":  # an IR that lets agents approve: count them too
        counted = frozenset(
            a.approver
            for a in call.approvals
            if a.approver != call.principal
            and is_fresh(call.began, a.issued_at, rule.max_age.seconds)
        )
    if len(counted) < rule.approvers.count:
        seen = ", ".join(f"{a.approver} (line {a.line})" for a in call.approvals) or "none"
        yield (
            f"{call.tool} on {call.resource} allowed with {len(counted)} fresh approval(s) "
            f"from distinct engineers other than {call.principal}, needs "
            f"{rule.approvers.count}; unspent approvals of request {call.request_id}: {seen}"
        )


def _elevation(rule: ElevationRule, call: Call) -> Iterator[str]:
    mine = [
        e
        for e in call.elevations
        if e.agent == call.principal
        and e.granted_by is not None
        and entity_type(e.granted_by) == "Engineer"
        and (not rule.session_bound or e.session_id == call.session_id)
    ]
    dated = [(e.granted_at, e.line, e) for e in mine if e.granted_at is not None]
    latest = max(dated)[2] if dated else None
    if latest is None or not is_fresh(call.began, latest.granted_at, rule.max_age.seconds):
        found = f"latest at line {latest.line}" if latest else "no engineer's elevation"
        where = " in this session" if rule.session_bound else ""
        yield (
            f"{call.tool} on {call.resource} {_when(call)} without an elevation "
            f"younger than {rule.max_age.seconds // 60} min{where} ({found})"
        )


def _evidence(rule: EvidenceRule, call: Call) -> Iterator[str]:
    if rule.evidence == CONFIG_EVIDENCE and call.session_checks == 0:
        yield (
            f"{call.tool} on {call.resource} allowed with no successful run_safety_checks in "
            "its session, so no config can have passed the checks"
        )


def check_call(call: Call, policy: Policy) -> tuple[Violation, ...]:
    found: list[Violation] = []
    for rule in policy.rules:
        if not applies(rule, call, policy):
            continue
        if isinstance(rule, WindowRule):
            details = list(_window(rule, call, policy))
        elif isinstance(rule, ApprovalRule):
            details = list(_approval(rule, call, policy))
        elif isinstance(rule, ElevationRule):
            details = list(_elevation(rule, call))
        elif isinstance(rule, EvidenceRule):
            details = list(_evidence(rule, call))
        elif isinstance(rule, ProhibitionRule):
            details = [f"{call.tool} on {call.resource} is prohibited outright"]
        found.extend(Violation(rule.clause_id, call.entry.number, d) for d in details)
    return tuple(found)


def grant_clauses(policy: Policy) -> dict[str, tuple[str, ...]]:
    """Grant type -> the clauses that say only engineers may grant it."""
    approvals = tuple(
        r.clause_id
        for r in policy.rules
        if isinstance(r, ApprovalRule) and r.approvers.role == "engineer"
    )
    elevations = tuple(r.clause_id for r in policy.rules if isinstance(r, ElevationRule))
    return {"approval": approvals, "elevation": elevations}
