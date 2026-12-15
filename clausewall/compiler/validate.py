"""Semantic checks of IR rules against the tool catalog, inventory and calendars.

Problems are returned, not raised: the next compiler step turns each one into a refusal with a
clarifying question about the slot it names. An approval count above the engineers in the
inventory (the requester never counts) is one of them: no call could ever be approved. Shape
errors (a missing slot, a wrong type) are already rejected by the pydantic models in ``ir.py``.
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
    "unmeetable_approval",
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


def _approval_problems(rule: ApprovalRule) -> list[Problem]:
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


def _elevation_problems(rule: ElevationRule) -> list[Problem]:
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


def _evidence_problems(rule: EvidenceRule, catalog: Catalog) -> list[Problem]:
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
            return _approval_problems(rule)
        case ElevationRule():
            return _elevation_problems(rule)
        case EvidenceRule():
            return _evidence_problems(rule, catalog)
        case ProhibitionRule():
            return []  # nothing lifts it, so there is nothing kind-specific to check


def _most_approvers(inventory: Inventory, requester: str) -> int:
    """How many engineers can approve a call ``requester`` makes: the requester never counts."""
    return len(inventory.engineers) - (requester == "engineer")


def _count_problems(rule: AnyRule, inventory: Inventory) -> list[Problem]:
    """An approval count no call of the rule can ever meet: the rule could never let one through.

    Judged by the requester for whom the most engineers can approve (an agent, where the rule
    names one); the engineer half of an "anyone" rule alone is a warning
    (``approval_count_warnings``)."""
    if not isinstance(rule, ApprovalRule) or rule.approvers.role != "engineer":
        return []
    best = _most_approvers(inventory, "engineer" if rule.principal == "engineer" else "agent")
    if rule.approvers.count <= best:
        return []
    known = len(inventory.engineers)
    requester = (
        ", and the requester, an engineer, never counts" if rule.principal == "engineer" else ""
    )
    return [
        Problem(
            code="unmeetable_approval",
            slot="approvers.count",
            message=f"{rule.approvers.count} engineers must approve, but the inventory lists "
            f"{known} engineer{'s' if known != 1 else ''}{requester}, so no "
            f"call could ever be approved. Lower the count to at most {best}, or add engineers "
            "to the inventory",
        )
    ]


def approval_count_warnings(rules: Iterable[AnyRule], inventory: Inventory) -> list[Problem]:
    """A warning for each "anyone" approval rule whose count only agents' calls can meet: the
    requester never approves, so an engineer's call has one engineer fewer to ask."""
    most = _most_approvers(inventory, "engineer")
    return [
        Problem(
            code="unmeetable_approval",
            slot="approvers.count",
            message=f"{rule.clause_id} needs {rule.approvers.count} engineers, but an engineer's "
            f"own call can get at most {most} (the inventory lists {len(inventory.engineers)}, "
            "and the requester never counts), so engineers' calls can never be approved",
        )
        for rule in rules
        if isinstance(rule, ApprovalRule)
        and rule.principal == "anyone"
        and rule.approvers.role == "engineer"
        and most < rule.approvers.count <= len(inventory.engineers)
    ]


def validate_rule(
    rule: AnyRule, catalog: Catalog, inventory: Inventory, calendars: Mapping[str, Calendar]
) -> list[Problem]:
    """Every semantic problem of one rule; an empty list means it may be emitted."""
    return [
        *_scope_problems(rule, catalog, inventory),
        *_kind_problems(rule, catalog, calendars),
        *_count_problems(rule, inventory),
    ]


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


_LISTED_TOOLS = 3  # a warning names this many tools, then says how many more


def _cells_text(cells: Iterable[Cell]) -> str:
    tools = sorted({tool for _, tool, _ in cells})
    more = len(tools) - _LISTED_TOOLS
    return ", ".join(tools[:_LISTED_TOOLS]) + (f" and {more} more" if more > 0 else "")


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
            pair = frozenset({ban.clause_id, other.clause_id})
            unreachable = _unreachable(ban, other, cells) if isinstance(other, ApprovalRule) else ""
            if unreachable and cells[ban.clause_id] & cells[other.clause_id]:
                blocked.add(pair)
                blocking.append(
                    Problem(code="unreachable_rule", slot="actions", message=unreachable)
                )
            elif message := _overlap_message(ban, other, cells):
                found.append((pair, message))
    found += _subsumed(rules, cells)
    return blocking, [*_per_pair(found, blocked), *approval_count_warnings(rules, inventory)]


def _overlap_message(ban: AnyRule, other: AnyRule, cells: Mapping[str, frozenset[Cell]]) -> str:
    """How ``ban`` overlaps ``other`` (a warning), or "" if they share no call."""
    shared = cells[ban.clause_id] & cells[other.clause_id]
    if not shared:
        return ""
    approval = isinstance(other, ApprovalRule)
    what = "holds for approval" if approval else "also denies"
    effect = (
        "no approval lets those through" if approval else f"{other.clause_id} is redundant there"
    )
    extent = "every call" if shared == cells[other.clause_id] else "some calls"
    return (
        f"{ban.clause_id} always denies {extent} that {other.clause_id} {what} "
        f"({_cells_text(shared)}): {effect}"
    )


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
    """One short line per pair of rules, the first way found that they overlap (another way the
    same pair overlaps adds nothing the author must do); none for a pair that blocks."""
    first: dict[frozenset[str], str] = {}
    for pair, message in found:
        if pair not in blocked:
            first.setdefault(pair, message)
    return [
        Problem(code="overlapping_rule", slot="actions", message=message)
        for message in first.values()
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
                f"covers the same way ({_cells_text(mine)})"
            )
            warnings.append((frozenset({rule.clause_id, wider.clause_id}), message))
            break  # one wider rule is enough to say so
    return warnings
