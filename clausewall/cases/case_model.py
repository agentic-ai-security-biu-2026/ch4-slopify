"""The generated test case: one request, its facts and its expected outcome, as stored JSON.

``cases.json`` beside a bundle holds these, one per line; ``case_generator`` makes them from the
IR and ``case_runner`` runs them against a bundle. See ``cases/__init__.py`` for the method.
"""

import json
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, TypeAdapter

from clausewall.canonical import parse_utc_text
from clausewall.catalog import NAMESPACE, EntityUid
from clausewall.gateway.claims import Evidence
from clausewall.gateway.engine import Outcome, ToolContext


class ClaimReport(BaseModel):
    """A status report and what the gateway observed, for the claims cases of rule P4."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    executed: tuple[tuple[str, str], ...]
    healthy: tuple[str, ...]
    checked_applied: tuple[str, ...]
    approvers: tuple[str, ...] = ()
    elevations: tuple[tuple[str, int], ...] = ()  # (engineer, age in seconds at the post)
    # (engineer, tool, env) of each approval the gateway recorded, as ``Evidence.approved_calls``
    # holds them (env "" = the platform); None = names only (``approvers``)
    approved_calls: tuple[tuple[str, str, str], ...] | None = None

    def evidence(self) -> Evidence:
        calls = None if self.approved_calls is None else frozenset(self.approved_calls)
        return Evidence(
            executed=frozenset(self.executed),
            healthy=frozenset(self.healthy),
            checked_applied=frozenset(self.checked_applied),
            changed=frozenset(),
            # as the gateway derives them: every engineer of an approved call is an approver
            approvers=frozenset(self.approvers) | {who for who, _, _ in calls or ()},
            elevations=frozenset(self.elevations),
            approved_calls=calls,
        )


class ApprovedCall(BaseModel):
    """One approval as the gateway records it: who approved which held call, and how long ago.

    The gateway counts it for a call only if the held call is exactly that call (same requester,
    tool, resource and full args hash: ``HeldCall.same_call``), the approver is an engineer other
    than the requester, and it is fresh; distinct engineers are counted once."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    approver: str  # "Engineer::alice" (or "Agent::agent": an agent approving, never counted)
    requester: str  # the held call's: "Agent::agent"
    tool: str
    resource: str  # "Environment::prod-checkout" | "Platform::slopify"
    args_sha256: str
    age_seconds: int  # at the case's ``now``; negative = dated in the future


class Case(BaseModel):
    """One request with its expected outcome. ``blame``: clauses that must determine a non-allow."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clause_id: str
    name: str
    principal: str  # "Agent::agent"
    tool: str
    resource: str  # "Environment::prod-checkout" | "Platform::slopify"
    now: str
    fresh_approver_count: int
    elevation_granted_at: str | None
    config_sha256: str
    checked_config_sha256s: tuple[str, ...]
    unbacked_claims: tuple[str, ...]
    expect: Outcome
    blame: tuple[str, ...]
    skipped: str | None = None
    report: ClaimReport | None = None  # claims cases: unbacked_claims is what the matcher must say
    # approval-binding cases: the call's args hash and the approvals recorded, from which the
    # gateway's own functions must count exactly ``fresh_approver_count``; None = the count is
    # given as is (the fact decides nothing about binding)
    args_sha256: str | None = None
    approved_calls: tuple[ApprovedCall, ...] | None = None
    # a call the gateway re-reads as another catalog tool (its SQL, CONTRACTS.md 6.1): decided
    # against both ``tool``'s action and this one's, fail-closed; None = ``tool`` alone
    evaluated_as: str | None = None

    def context(self) -> ToolContext:
        granted = self.elevation_granted_at
        return ToolContext(
            now=parse_utc_text(self.now),
            fresh_approver_count=self.fresh_approver_count,
            elevation_granted_at=None if granted is None else parse_utc_text(granted),
            config_sha256=self.config_sha256,
            checked_config_sha256s=frozenset(self.checked_config_sha256s),
            unbacked_claims=frozenset(self.unbacked_claims),
        )

    def actions(self) -> tuple[EntityUid, ...]:
        """The Cedar actions the gateway decides this call against: the tool called, then the
        tool it is re-read as, if any."""
        own = EntityUid(type=f"{NAMESPACE}::Action", id=self.tool)
        if self.evaluated_as is None:
            return (own,)
        return own, EntityUid(type=f"{NAMESPACE}::Action", id=self.evaluated_as)

    def uids(self) -> tuple[EntityUid, EntityUid, EntityUid]:
        principal_type, principal_id = self.principal.split("::")
        resource_type, resource_id = self.resource.split("::")
        return (
            EntityUid(type=f"{NAMESPACE}::{principal_type}", id=principal_id),
            EntityUid(type=f"{NAMESPACE}::Action", id=self.tool),
            EntityUid(type=f"{NAMESPACE}::{resource_type}", id=resource_id),
        )


_CASES = TypeAdapter(tuple[Case, ...])


def cases_to_json(cases: Iterable[Case]) -> str:
    """Deterministic: one case per line, sorted keys."""
    lines = (json.dumps(case.model_dump(mode="json"), sort_keys=True) for case in cases)
    return "[\n" + ",\n".join(lines) + "\n]\n"


def cases_from_json(text: str) -> tuple[Case, ...]:
    return _CASES.validate_json(text)
