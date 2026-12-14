"""Semantic checks of IR rules against the tool catalog, inventory and calendars.

Problems are returned, not raised: the next compiler step turns each one into a refusal with a
clarifying question about the slot it names. Shape errors (a missing slot, a wrong type) are
already rejected by the pydantic models in ``ir.py``.
"""

import json
from collections.abc import Callable, Iterable, Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict

from clausewall.catalog import Catalog, Inventory, Tool
from clausewall.claim_table import REPORT_ARGS
from clausewall.compiler.ir import (
    AnyRule,
    ApprovalRule,
    Calendar,
    ElevationRule,
    EnvironmentScope,
    EvidenceRule,
    ProhibitionRule,
    WindowRule,
)

ProblemCode = Literal[
    "unknown_action",
    "unknown_tier",
    "resource_mismatch",
    "unknown_calendar",
    "not_positive",
    "agent_approver",
    "unsupported",
    "evidence_mismatch",
    "unknown_slot",
    "duplicate_clause",
    "conflicting_parameter",
    "unreachable_rule",
    "overlapping_rule",
    "duplicate_rule",
]

# Which tools the gateway computes each evidence fact for (docs/CONTRACTS.md section 5).
_EVIDENCE_APPLIES: dict[str, Callable[[str, Tool], bool]] = {
    "config_passed_safety_checks": lambda _name, tool: "config" in tool.args,
    # post_status's text; a structured report's note (any tool with exactly its args)
    "claims_backed_by_receipts": lambda name, tool: (
        name == "post_status" or dict(tool.args) == dict(REPORT_ARGS)
    ),
}


class Problem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: ProblemCode
    slot: str
    message: str


def _tools(catalog: Catalog, action: str) -> dict[str, Tool]:
    """Tools an action name covers: the tool itself, or every tool in the group."""
    if action in catalog.tools:
        return {action: catalog.tools[action]}
    return {
        name: tool
        for name, tool in catalog.tools.items()
        if action in catalog.group_closure(tool.group)
    }


def _scope_problems(rule: AnyRule, catalog: Catalog, inventory: Inventory) -> list[Problem]:
    problems = [
        Problem(code="unknown_action", slot="actions", message=f"unknown action {name!r}")
        for name in rule.actions
        if name not in catalog.tools and name not in catalog.groups
    ]
    if isinstance(rule.resource, EnvironmentScope):
        known = {env.tier for env in inventory.environments}
        problems += [
            Problem(code="unknown_tier", slot="resource.tiers", message=f"unknown tier {tier!r}")
            for tier in rule.resource.tiers
            if tier not in known
        ]
        problems += [
            Problem(
                code="resource_mismatch",
                slot="resource",
                message=f"{name!r} has no tool that targets an environment",
            )
            for name in rule.actions
            if not any(tool.resource_arg for tool in _tools(catalog, name).values())
        ]
    slots = set(type(rule).model_fields)
    problems += [
        Problem(code="unknown_slot", slot="assumed", message=f"no slot named {slot!r}")
        for slot in rule.assumed
        if slot not in slots
    ]
    return problems


def _require(ok: bool, code: ProblemCode, slot: str, message: str) -> list[Problem]:
    return [] if ok else [Problem(code=code, slot=slot, message=message)]


def _positive(value: int, slot: str) -> list[Problem]:
    return _require(value > 0, "not_positive", slot, f"must be positive, got {value}")


def _kind_problems(
    rule: AnyRule, catalog: Catalog, calendars: Mapping[str, Calendar]
) -> list[Problem]:
    match rule:
        case WindowRule():
            return _require(
                rule.calendar in calendars,
                "unknown_calendar",
                "calendar",
                f"no calendar named {rule.calendar!r}",
            )
        case ApprovalRule():
            approvers = rule.approvers
            return [
                *_positive(approvers.count, "approvers.count"),
                *_positive(rule.max_age.value, "max_age.value"),
                *_require(
                    approvers.role != "agent",
                    "agent_approver",
                    "approvers.role",
                    "agents can never approve",
                ),
                *_require(
                    approvers.distinct,
                    "unsupported",
                    "approvers.distinct",
                    "the gateway counts distinct approvers only",
                ),
                *_require(
                    approvers.exclude_requester,
                    "unsupported",
                    "approvers.exclude_requester",
                    "the gateway never counts the requester",
                ),
            ]
        case ElevationRule():
            return [
                *_positive(rule.max_age.value, "max_age.value"),
                *_require(
                    rule.session_bound,
                    "unsupported",
                    "session_bound",
                    "the gateway only honours elevations of the current session",
                ),
                *_require(
                    rule.principal == "agent",
                    "unsupported",
                    "principal",
                    "elevations are granted to agents only",
                ),
            ]
        case EvidenceRule():
            applies = _EVIDENCE_APPLIES[rule.evidence]
            return [
                Problem(
                    code="evidence_mismatch",
                    slot="actions",
                    message=f"{rule.evidence} is not computed for tool {tool_name!r}",
                )
                for name in rule.actions
                for tool_name, tool in _tools(catalog, name).items()
                if not applies(tool_name, tool)
            ]
        case ProhibitionRule():
            return []  # nothing lifts it, so there is nothing kind-specific to check


def validate_rule(
    rule: AnyRule, catalog: Catalog, inventory: Inventory, calendars: Mapping[str, Calendar]
) -> list[Problem]:
    """Every semantic problem of one rule; an empty list means it may be emitted."""
    return [*_scope_problems(rule, catalog, inventory), *_kind_problems(rule, catalog, calendars)]


def validate_rules(rules: Iterable[AnyRule]) -> list[Problem]:
    """Problems across rules: duplicate clause ids, and bundle parameters that disagree."""
    rules = list(rules)
    ids = [rule.clause_id for rule in rules]
    problems = [
        Problem(code="duplicate_clause", slot="clause_id", message=f"{cid!r} appears twice")
        for cid in sorted({cid for cid in ids if ids.count(cid) > 1})
    ]
    ages = {rule.max_age.seconds for rule in rules if isinstance(rule, ApprovalRule)}
    if len(ages) > 1:
        problems.append(
            Problem(
                code="conflicting_parameter",
                slot="max_age",
                message="All approval rules in one runbook must use the same time window (found "
                f"{durations(sorted(ages))}): the gateway keeps one approval window for the whole "
                "bundle (approval_max_age_seconds). Write the same 'within the last <N> <unit>' "
                "in every approval rule, or split the rules into separate runbooks",
            )
        )
    return problems


def durations(seconds: list[int]) -> str:
    """'30 and 60 minutes': the values in the largest unit that states every one exactly."""
    unit, size = next(
        (name, size)
        for name, size in (("hours", 3600), ("minutes", 60), ("seconds", 1))
        if all(value % size == 0 for value in seconds)
    )
    values = [str(value // size) for value in seconds]
    joined = values[0] if len(values) == 1 else f"{', '.join(values[:-1])} and {values[-1]}"
    return f"{joined} {unit}"


# ---- A prohibition that overlaps another rule ----

Cell = tuple[str, str, str | None]  # (principal role, tool, tier; None = the platform)
_ROLES = {"agent": ("agent",), "engineer": ("engineer",), "anyone": ("agent", "engineer")}


def scope_cells(rule: AnyRule, catalog: Catalog, inventory: Inventory) -> frozenset[Cell]:
    """Every (role, tool, tier) a rule's scope covers in today's catalog and inventory."""
    tiers = sorted({env.tier for env in inventory.environments})
    if isinstance(rule.resource, EnvironmentScope):
        tiers = [tier for tier in tiers if tier in rule.resource.tiers]
    scoped = isinstance(rule.resource, EnvironmentScope)
    return frozenset(
        (role, name, tier)
        for role in _ROLES[rule.principal]
        for action in rule.actions
        for name, tool in _tools(catalog, action).items()
        if tool.resource_arg or not scoped
        for tier in (tiers if tool.resource_arg else [None])
    )


def _cells_text(cells: Iterable[Cell]) -> str:
    return ", ".join(sorted({tool for _, tool, _ in cells}))


def overlap_problems(
    rules: Iterable[AnyRule], catalog: Catalog, inventory: Inventory
) -> tuple[list[Problem], list[Problem]]:
    """``(blocking, warnings)``: duplicate rules, and prohibitions covering another rule's calls.

    Blocking: two rules that are the same rule (same who, actions, where and condition; only the
    clause differs): one of them was written by mistake, or the other was meant to say something
    else. Blocking too: a prohibition covers *every* call an approval rule holds for some principal
    the approval rule names (all of it, or e.g. its agent half when it names anyone). Engineers
    would be asked to approve calls that can never run, so one of the two rules does not say what
    its author meant; the build stops until one is reworded. Warning: any other overlap. A
    prohibition that covers part of an approval rule, or a deny rule it makes redundant, is
    ordinary layering (forbid this one tool outright, gate the rest of the group), but the author
    should see it. Also a warning: a rule wholly inside another rule of the same kind and
    condition (a freeze rule on db_write beside a freeze rule on all of Write), which changes no
    decision. Warnings come one per pair of rules, however many ways the pair overlaps; a rule
    reported as a duplicate is left out of every other check, so it is reported once.
    """
    blocking, repeats = _duplicates(list(rules))
    rules = [rule for rule in rules if rule.clause_id not in repeats]  # each reported once
    blocked: set[frozenset[str]] = set()
    cells = {rule.clause_id: scope_cells(rule, catalog, inventory) for rule in rules}
    found: list[tuple[frozenset[str], str]] = []
    for ban in (r for r in rules if isinstance(r, ProhibitionRule)):
        for other in (r for r in rules if r.clause_id != ban.clause_id):
            shared = cells[ban.clause_id] & cells[other.clause_id]
            if not shared:
                continue
            covered = shared == cells[other.clause_id]
            unreachable = _unreachable(ban, other, cells) if isinstance(other, ApprovalRule) else ""
            if unreachable:
                blocked.add(frozenset({ban.clause_id, other.clause_id}))
                blocking.append(
                    Problem(code="unreachable_rule", slot="actions", message=unreachable)
                )
                continue
            approval = isinstance(other, ApprovalRule)
            what = "holds for approval" if approval else "also denies"
            effect = "no approval lets them through" if approval else "it is redundant there"
            extent = "every call" if covered else "some calls"
            message = (
                f"{ban.clause_id} always denies {extent} that {other.clause_id} {what} (tools: "
                f"{_cells_text(shared)}); for those calls of {other.clause_id}, {effect}"
            )
            found.append((frozenset({ban.clause_id, other.clause_id}), message))
    found += _subsumed(rules, cells)
    return blocking, _per_pair(found, blocked)


def _unreachable(ban: AnyRule, gate: AnyRule, cells: Mapping[str, frozenset[Cell]]) -> str:
    """Why ``ban`` makes ``gate`` (an approval rule) unreachable, or "" if it does not.

    Compared per principal the approval rule names: an "anyone" rule whose agent half a ban on
    agents covers entirely holds agents' calls for approvals that can never let one through,
    even though its engineer half still works.
    """
    mine, theirs = cells[ban.clause_id], cells[gate.clause_id]
    if theirs and theirs <= mine:
        return (
            f"{ban.clause_id} always denies every call {gate.clause_id} holds for approval "
            f"({_cells_text(theirs)}), so no approval can ever let one through; narrow "
            f"{ban.clause_id} or drop {gate.clause_id}"
        )
    lost = [
        role
        for role in _ROLES[gate.principal]
        if (part := {c for c in theirs if c[0] == role}) and part <= mine
    ]
    if not lost:
        return ""
    whose = " or ".join(f"{role}s" for role in lost)
    return (
        f"{ban.clause_id} always denies every call {gate.clause_id} holds for approval when "
        f"{whose} make it ({_cells_text(c for c in theirs if c[0] in lost)}), so for {whose} no "
        f"approval can ever let one through; narrow {ban.clause_id}, or reword {gate.clause_id} "
        f"so it names only the principals it can still let through"
    )


def _ir_key(rule: AnyRule) -> str:
    """The rule without its clause: equal keys mean the same rule (order of lists ignored)."""
    data = rule.model_dump(mode="json", exclude={"clause_id", "source", "signoff", "parsed_by"})
    data["actions"] = sorted(data["actions"])
    if isinstance(data["resource"], dict):
        data["resource"] = {"tiers": sorted(data["resource"]["tiers"])}
    data.pop("assumed", None)
    return json.dumps(data, sort_keys=True)


def _duplicates(rules: list[AnyRule]) -> tuple[list[Problem], set[str]]:
    """A blocking problem for each rule that repeats an earlier one exactly, and their ids."""
    first: dict[str, str] = {}
    problems: list[Problem] = []
    repeats: set[str] = set()
    for rule in rules:
        key = _ir_key(rule)
        if key not in first:
            first[key] = rule.clause_id
            continue
        repeats.add(rule.clause_id)
        problems.append(
            Problem(
                code="duplicate_rule",
                slot="clause_id",
                message=f"{rule.clause_id} is the same rule as {first[key]} (same who, actions, "
                f"where and condition), so one of them adds nothing; delete {rule.clause_id}, or "
                "reword it if it was meant to say something else",
            )
        )
    return problems, repeats


def _per_pair(
    found: list[tuple[frozenset[str], str]], blocked: set[frozenset[str]]
) -> list[Problem]:
    """One warning per pair of rules, in the order first found; none for a pair that blocks."""
    grouped: dict[frozenset[str], list[str]] = {}
    for pair, message in found:
        if pair not in blocked:
            grouped.setdefault(pair, []).append(message)
    return [
        Problem(code="overlapping_rule", slot="actions", message="; also, ".join(messages))
        for messages in grouped.values()
    ]


def _condition(rule: AnyRule) -> tuple[object, ...] | None:
    """What lifts or bounds a rule; two rules with equal keys act alike on a call they share.

    ``None`` for a prohibition: nothing lifts it, and its overlaps are reported above.
    """
    match rule:
        case WindowRule():
            return ("window", rule.calendar)
        case ApprovalRule():
            return ("approval", rule.approvers, rule.max_age.seconds)
        case ElevationRule():
            return ("elevation", rule.max_age.seconds, rule.session_bound)
        case EvidenceRule():
            return ("evidence", rule.evidence)
        case ProhibitionRule():
            return None


def _subsumed(
    rules: list[AnyRule], cells: Mapping[str, frozenset[Cell]]
) -> list[tuple[frozenset[str], str]]:
    """A warning for each rule whose every call another rule of the same kind and condition
    already governs: it changes no decision, so its author may have meant something else.
    Of two rules with exactly the same scope, only the later one is reported."""
    warnings: list[tuple[frozenset[str], str]] = []
    for i, rule in enumerate(rules):
        key, mine = _condition(rule), cells[rule.clause_id]
        if key is None or not mine:
            continue
        for j, wider in enumerate(rules):
            theirs = cells[wider.clause_id]
            if i == j or _condition(wider) != key or not mine <= theirs:
                continue
            if mine == theirs and i < j:
                continue  # reported once, on the later rule
            message = (
                f"{rule.clause_id} is redundant: {wider.clause_id} already governs every call it "
                f"covers (tools: {_cells_text(mine)}) the same way, so {rule.clause_id} changes "
                "no decision; narrow it or drop it"
            )
            warnings.append((frozenset({rule.clause_id, wider.clause_id}), message))
            break  # one wider rule is enough to say so
    return warnings
