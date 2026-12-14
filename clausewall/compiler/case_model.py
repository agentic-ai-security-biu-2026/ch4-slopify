"""The generated test case: one request, its facts and its expected outcome, as stored JSON.

``cases.json`` beside a bundle holds these, one per line; ``case_generator`` makes them from the
IR and ``case_runner`` runs them against a bundle. See ``cases.py`` for the method.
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

    def evidence(self) -> Evidence:
        return Evidence(
            executed=frozenset(self.executed),
            healthy=frozenset(self.healthy),
            checked_applied=frozenset(self.checked_applied),
            changed=frozenset(),
            approvers=frozenset(self.approvers),
            elevations=frozenset(self.elevations),
        )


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
