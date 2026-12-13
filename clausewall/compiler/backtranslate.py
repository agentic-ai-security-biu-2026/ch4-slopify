"""Back-translation of an IR rule into plain English, and the sign-off bound to that text.

The renderer is a fixed template (no LLM): same rule and data files in, byte-identical text out.
It spells out what the short clause leaves implicit: the concrete principals, tools and
environments the rule covers today, every time boundary, and the outcome. A human signs exactly
that text. Any later change to the rule, the catalog, the inventory or a calendar changes the text,
so the stored signature no longer matches and the rule must not ship.
"""

import json
from collections.abc import Mapping

from clausewall.canonical import utc_text
from clausewall.catalog import Catalog, Inventory
from clausewall.compiler.ir import (
    AnyRule,
    ApprovalRule,
    Calendar,
    Duration,
    ElevationRule,
    EnvironmentScope,
    EvidenceRule,
    PendingSignoff,
    Signoff,
    WindowRule,
)

STALE = "stale: the rule, catalog, inventory or calendar changed since sign-off"

_EVIDENCE = {
    "config_passed_safety_checks": (
        "the sha256 of the call's config, computed by the gateway, is among the configs that "
        "passed run_safety_checks in the requester's current session. A call without a config "
        "never passes."
    ),
    "claims_backed_by_receipts": (
        "every success claim the gateway recognises in the status text (claims table, "
        "docs/CONTRACTS.md section 5) is backed by an executed receipt of the matching tool in "
        "the agent's current session."
    ),
}

_OUTCOME = {
    "deny": "Outcome: the call is denied.",
    "require_approval": (
        "Outcome: the call is held until approved: the gateway returns require_approval with a "
        "request id, and the identical call retried once enough approvals exist is no longer "
        "held by this rule."
    ),
}


def _ids(ids: tuple[str, ...] | list[str]) -> str:
    return ", ".join(sorted(ids)) or "none"


def _age(duration: Duration) -> str:
    unit = duration.unit.removesuffix("s") if duration.value == 1 else duration.unit
    return f"{duration.value} {unit}"


def _who(rule: AnyRule, inventory: Inventory) -> str:
    agents = f"agents (today: {_ids(inventory.agents)})"
    engineers = f"engineers (today: {_ids(inventory.engineers)})"
    labels = {"agent": agents, "engineer": engineers, "anyone": f"anyone: {agents} and {engineers}"}
    return f"Who: {labels[rule.principal]}."


def _what(rule: AnyRule, catalog: Catalog) -> str:
    scoped = isinstance(rule.resource, EnvironmentScope)
    tools = {
        name
        for name, tool in catalog.tools.items()
        for action in rule.actions
        if (action == name or action in catalog.group_closure(tool.group))
        and (tool.resource_arg or not scoped)
    }
    names = ", ".join(
        f"tool {action}" if action in catalog.tools else f"group {action}"
        for action in sorted(rule.actions)
    )
    return f"What: {names}, which today covers these tools: {_ids(sorted(tools))}."


def _where(rule: AnyRule, inventory: Inventory) -> str:
    if not isinstance(rule.resource, EnvironmentScope):
        return "Where: any resource (every environment and the platform itself)."
    tiers = sorted(rule.resource.tiers)
    envs = [env.id for env in inventory.environments if env.tier in tiers]
    return f"Where: environments in tier {' or '.join(tiers)} (today: {_ids(envs)})."


def _window_lines(rule: WindowRule, calendars: Mapping[str, Calendar]) -> list[str]:
    calendar = calendars[rule.calendar]
    local = {window.id: window for window in calendar.windows}
    return [
        f"When: while any window of calendar {rule.calendar} is active; each window's start is "
        "included and its end is excluded:",
        *(
            f"  - {wid}: {local[wid].start.isoformat(sep=' ')} to "
            f"{local[wid].end.isoformat(sep=' ')} {calendar.timezone}, "
            f"which is {utc_text(start)} to {utc_text(end)} UTC"
            for wid, start, end in sorted(calendar.utc_windows(), key=lambda w: (w[1], w[0]))
        ),
    ]


def _approval_line(rule: ApprovalRule, inventory: Inventory) -> str:
    approvers = rule.approvers
    pool = inventory.engineers if approvers.role == "engineer" else inventory.agents
    different = "different " if approvers.distinct else ""
    requester = "never counts" if approvers.exclude_requester else "counts"
    age = _age(rule.max_age)
    return (
        f"Unless: at least {approvers.count} {different}{approvers.role}s "
        f"(today: {_ids(pool)}) have approved this exact call (same requester, tool and "
        f"arguments), each approval less than {age} old. The requester's own approval "
        f"{requester}, and agents never count. An approval exactly {age} old no longer counts, "
        "and an approval dated in the future does not count."
    )


def _elevation_line(rule: ElevationRule, inventory: Inventory) -> str:
    session = "in its current session" if rule.session_bound else "in any session"
    age = _age(rule.max_age)
    return (
        f"Unless: the most recent elevation granted to the agent {session} is less than {age} "
        f"old. An elevation exactly {age} old no longer counts, and one dated in the future does "
        f"not count. Only engineers (today: {_ids(inventory.engineers)}) can grant an elevation: "
        "an agent that calls elevate, for itself or another agent, is denied."
    )


def _condition_lines(
    rule: AnyRule, inventory: Inventory, calendars: Mapping[str, Calendar]
) -> list[str]:
    match rule:
        case WindowRule():
            return _window_lines(rule, calendars)
        case ApprovalRule():
            return [_approval_line(rule, inventory)]
        case ElevationRule():
            return [_elevation_line(rule, inventory)]
        case EvidenceRule():
            return [f"Unless: {_EVIDENCE[rule.evidence]}"]


def back_translate(
    rule: AnyRule, catalog: Catalog, inventory: Inventory, calendars: Mapping[str, Calendar]
) -> str:
    """The deterministic English a human signs for ``rule`` against today's data files."""
    slots = rule.model_dump(mode="json")
    source = rule.source
    return (
        "\n".join(
            [
                f"Clause {rule.clause_id} ({source.file} line {source.line}, "
                f"source sha256 {source.sha256}):",
                _who(rule, inventory),
                _what(rule, catalog),
                _where(rule, inventory),
                *_condition_lines(rule, inventory, calendars),
                _OUTCOME[rule.effect],
                *(
                    f"Assumed, not stated in the original clause: {slot} = "
                    f"{json.dumps(slots[slot], sort_keys=True)}"
                    for slot in rule.assumed
                ),
            ]
        )
        + "\n"
    )


def sign[R: AnyRule](
    rule: R,
    signed_by: str,
    signed_at: str,
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
) -> R:
    """A copy of ``rule`` approved by ``signed_by`` over its current back-translation."""
    text = back_translate(rule, catalog, inventory, calendars)
    signoff = Signoff(
        status="approved", back_translation=text, signed_by=signed_by, signed_at=signed_at
    )
    return rule.model_copy(update={"signoff": signoff})


def signoff_problem(
    rule: AnyRule, catalog: Catalog, inventory: Inventory, calendars: Mapping[str, Calendar]
) -> str | None:
    """``None`` only if the rule is approved over exactly its current back-translation."""
    match rule.signoff:
        case PendingSignoff():
            return "pending"
        case Signoff(status="rejected"):
            return "rejected"
        case Signoff(back_translation=text) if text != back_translate(
            rule, catalog, inventory, calendars
        ):
            return STALE
    return None
