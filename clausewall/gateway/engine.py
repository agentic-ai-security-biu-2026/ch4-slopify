"""Fail-closed Cedar decision engine (docs/CONTRACTS.md sections 5 and 7).

``decide`` never raises and returns ``allow`` only when Cedar said Allow with no errors, using the
bundle's schema, for a principal and resource that exist in the bundle's entities.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import cedarpy

from clausewall.bundle import Bundle
from clausewall.canonical import utc_text
from clausewall.catalog import EntityUid

Outcome = Literal["allow", "deny", "require_approval"]
NO_ELEVATION = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class ToolContext:
    """The six request facts the gateway computes (section 5). Every field is required."""

    now: datetime
    fresh_approver_count: int
    elevation_granted_at: datetime | None  # None = no elevation in the current session
    config_sha256: str
    checked_config_sha256s: frozenset[str]
    unbacked_claims: frozenset[str]

    def to_cedar(self) -> dict[str, object]:
        return {
            "now": utc_text(self.now),
            "fresh_approver_count": self.fresh_approver_count,
            "elevation_granted_at": utc_text(self.elevation_granted_at or NO_ELEVATION),
            "config_sha256": self.config_sha256,
            "checked_config_sha256s": sorted(self.checked_config_sha256s),
            "unbacked_claims": sorted(self.unbacked_claims),
        }


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    reason: str | None  # section 7 reason code; None on allow
    policy_ids: tuple[str, ...] = ()
    clauses: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


def decide(
    bundle: Bundle,
    principal: EntityUid,
    action: EntityUid,
    resource: EntityUid,
    context: ToolContext,
) -> Decision:
    """Evaluate one request against the bundle. Never raises; anything unexpected is a deny."""
    try:
        return _decide(bundle, principal, action, resource, context)
    except Exception as exc:  # fail closed
        return _evaluation_error((), (_describe(exc),))


def decide_reread(
    bundle: Bundle,
    principal: EntityUid,
    actions: tuple[EntityUid, ...],
    resource: EntityUid,
    context: ToolContext,
) -> Decision:
    """A call the gateway re-reads as another tool (SQL, CONTRACTS.md 6.1), decided against
    every action in ``actions``: the tool called and the tool it is evaluated as. One Cedar
    request per action, combined fail-closed: it is allowed only if every request is; any deny
    denies; otherwise any hold holds. A rule that names only the tool called (``db_write``)
    still holds a call re-read as ``drop_database``, and a rule on the evaluated tool still
    holds it too. The last action is the evaluated one: an allow is reported as its allow.
    Never raises."""
    if not actions:
        return _evaluation_error((), ("no action to evaluate",))
    decisions = tuple(decide(bundle, principal, a, resource, context) for a in actions)
    return combine(decisions)


def combine(decisions: tuple[Decision, ...]) -> Decision:
    """The fail-closed combination of one call's decisions (``decide_reread``): the strictest
    outcome wins (deny > require_approval > allow); the reason is the first such decision's,
    and the policy ids, clauses and errors of every decision with that outcome are merged."""
    if not decisions:
        return _evaluation_error((), ("no decision to combine",))
    strictest: tuple[Outcome, ...] = ("deny", "require_approval")
    for outcome in strictest:
        worst = [d for d in decisions if d.outcome == outcome]
        if worst:
            return Decision(
                outcome,
                worst[0].reason,
                tuple(sorted({p for d in worst for p in d.policy_ids})),
                tuple(sorted({c for d in worst for c in d.clauses})),
                tuple(dict.fromkeys(e for d in worst for e in d.errors)),
            )
    return decisions[-1]


def _decide(
    bundle: Bundle,
    principal: EntityUid,
    action: EntityUid,
    resource: EntityUid,
    context: ToolContext,
) -> Decision:
    if principal not in bundle.principals:
        return Decision("deny", "unknown_principal", errors=(f"unknown principal {principal}",))
    if resource not in bundle.entity_uids:
        return _evaluation_error((), (f"unknown resource {resource}",))
    if not isinstance(bundle.schema, cedarpy.Schema):
        return _evaluation_error((), ("no schema: refusing to evaluate",))
    request = {
        "principal": principal.to_cedar(),
        "action": action.to_cedar(),
        "resource": resource.to_cedar(),
        "context": context.to_cedar(),
    }
    result = cedarpy.is_authorized(request, bundle.policies, bundle.entities, bundle.schema)
    return _map(bundle, result)


def _map(bundle: Bundle, result: cedarpy.AuthzResult) -> Decision:
    policy_ids = tuple(sorted(result.diagnostics.reasons))
    errors = tuple(result.diagnostics.errors)
    if errors or result.decision not in (cedarpy.Decision.Allow, cedarpy.Decision.Deny):
        return _evaluation_error(policy_ids, errors or (f"cedar decision {result.decision}",))
    notes = [bundle.annotations[policy_id] for policy_id in policy_ids]  # KeyError -> deny
    clauses = tuple(sorted({note.clause for note in notes}))
    if result.decision is cedarpy.Decision.Allow:
        if not policy_ids:
            return _evaluation_error((), ("allow without a determining permit",))
        return Decision("allow", None, policy_ids, clauses)
    if not policy_ids:
        return Decision("deny", "no_matching_permit")
    if all(note.on_deny == "require_approval" for note in notes):
        return Decision("require_approval", "approval_required", policy_ids, clauses)
    return Decision("deny", "policy_forbid", policy_ids, clauses)


def _evaluation_error(policy_ids: tuple[str, ...], errors: tuple[str, ...]) -> Decision:
    return Decision("deny", "evaluation_error", policy_ids, errors=errors)


def _describe(exc: Exception) -> str:
    try:
        return f"{type(exc).__name__}: {exc}"
    except Exception:  # a broken __str__ must not escape decide()
        return type(exc).__name__
