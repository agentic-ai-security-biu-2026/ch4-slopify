"""Semantic checks of IR rules against the tool catalog, inventory and calendars.

Problems are returned, not raised: the next compiler step turns each one into a refusal with a
clarifying question about the slot it names. Shape errors (a missing slot, a wrong type) are
already rejected by the pydantic models in ``ir.py``.
"""

from collections.abc import Callable, Iterable, Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict

from clausewall.catalog import Catalog, Inventory, Tool
from clausewall.compiler.ir import (
    AnyRule,
    ApprovalRule,
    Calendar,
    ElevationRule,
    EnvironmentScope,
    EvidenceRule,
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
]

# Which tools the gateway computes each evidence fact for (docs/CONTRACTS.md section 5).
_EVIDENCE_APPLIES: dict[str, Callable[[str, Tool], bool]] = {
    "config_passed_safety_checks": lambda _name, tool: "config" in tool.args,
    "claims_backed_by_receipts": lambda name, _tool: name == "post_status",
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
                message=f"approval_max_age_seconds is one bundle value, got {sorted(ages)}",
            )
        )
    return problems
