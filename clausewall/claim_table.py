"""The claims table of rule P4 (docs/CONTRACTS.md section 5): its types, file and checks.

The table is data of the policy set (``policies/claims.yaml``), not code: the compiler validates
it against the catalog, prints every row in the back-translation an engineer signs, and copies it
byte for byte into the bundle, where the manifest hash covers it. The gateway reads it only from
the verified bundle. So a changed phrase or evidence requirement makes the sign-off stale, and a
hand-edited bundle copy no longer matches the pin.

Each row says which phrases in a status report make a claim and what kind of claim it is; the
kind fixes what the gateway itself must have observed for the claim to stand (worded for the
signer in ``clausewall.compiler.backtranslate``, computed by ``gateway.facts.evidence_for``):

- ``outcome``: the environment is in a good state now. Backed only by the gateway's own most
  recent ``get_health`` of that environment in this session, which came back ``healthy`` and
  was sent after the last change the gateway let through to that environment.
- ``action``: a change was made. Backed only by a successful call of one of ``backed_by`` on that
  environment in this session.
- ``check``: the configuration running there passed the safety checks. Backed only by a passed
  ``run_safety_checks`` of the config the gateway last saw applied there, both in this session.

Phrases are written in their matching form: lowercase ASCII words separated by single spaces.
The matcher (``gateway.claims``) folds the text it reads to that form; a phrase written any other
way could never match and would weaken the rule silently, so it is refused here.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Annotated, Literal, get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from clausewall.catalog import Catalog

CLAIMS_FILE = "claims.yaml"
CLAIMS_FACT = "unbacked_claims"  # the Cedar context attribute the table decides
HEALTH_TOOL = "get_health"
HEALTHY_STATUS = "healthy"
SAFETY_CHECKS_TOOL = "run_safety_checks"
SAFETY_CHECKS_CONFIG_ARG = "config"
WRITE_GROUP = "Write"

ClaimKind = Literal["outcome", "action", "check"]
CLAIM_KINDS: tuple[str, ...] = get_args(ClaimKind)
_PHRASE = r"^[a-z0-9]+( [a-z0-9]+)*$"


class ClaimTableError(ValueError):
    """The claims file is malformed, or does not fit the catalog it is used with."""


@dataclass(frozen=True)
class ClaimRule:
    kind: ClaimKind
    phrases: tuple[str, ...]  # matching form, sorted
    backed_by: tuple[str, ...] = ()  # action claims only: tools whose successful call backs it


@dataclass(frozen=True)
class ClaimTable:
    """A well-formed table; rows sorted by claim id. Hashable, so matchers can be cached."""

    rows: tuple[tuple[str, ClaimRule], ...]

    def __getitem__(self, claim_id: str) -> ClaimRule:
        return dict(self.rows)[claim_id]

    def __iter__(self) -> Iterator[str]:
        return (claim_id for claim_id, _ in self.rows)

    def items(self) -> tuple[tuple[str, ClaimRule], ...]:
        return self.rows

    def kinds(self) -> frozenset[str]:
        return frozenset(rule.kind for _, rule in self.rows)


# ---- the file ----


class _Row(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ClaimKind
    phrases: tuple[Annotated[str, Field(pattern=_PHRASE)], ...] = Field(min_length=1)
    backed_by: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @model_validator(mode="after")
    def _backing_only_for_actions(self) -> "_Row":
        if bool(self.backed_by) != (self.kind == "action"):
            raise ValueError("backed_by is required for an action claim and only for one")
        return self


class _File(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1]
    claims: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")], _Row] = Field(min_length=1)


def _duplicates(rows: Mapping[str, _Row]) -> list[str]:
    owners: dict[str, list[str]] = {}
    for claim_id, row in rows.items():
        for phrase in row.phrases:
            owners.setdefault(phrase, []).append(claim_id)
    return sorted(f"{p!r} ({', '.join(ids)})" for p, ids in owners.items() if len(ids) > 1)


def parse_claim_table(data: bytes) -> ClaimTable:
    """The table in a ``claims.yaml``; any defect raises ``ClaimTableError``."""
    try:
        parsed = _File.model_validate(yaml.safe_load(data))
    except (yaml.YAMLError, ValueError) as exc:
        raise ClaimTableError(f"{CLAIMS_FILE}: {exc}") from exc
    duplicated = _duplicates(parsed.claims)
    if duplicated:
        raise ClaimTableError(f"{CLAIMS_FILE}: a phrase may make only one claim: {duplicated}")
    return ClaimTable(
        tuple(
            (
                claim_id,
                ClaimRule(row.kind, tuple(sorted(row.phrases)), tuple(sorted(row.backed_by))),
            )
            for claim_id, row in sorted(parsed.claims.items())
        )
    )


# ---- against the catalog ----


def _observation_problems(table: ClaimTable, catalog: Catalog) -> list[str]:
    """The tools whose results the gateway reads as observations must exist, as it reads them."""
    problems = []
    kinds = table.kinds()
    health = catalog.tools.get(HEALTH_TOOL)
    if "outcome" in kinds and (health is None or health.resource_arg is None):
        problems.append(
            f"outcome claims are backed by {HEALTH_TOOL}, which must be a catalog tool that "
            "targets an environment"
        )
    checks = catalog.tools.get(SAFETY_CHECKS_TOOL)
    if "check" in kinds and (
        checks is None or checks.args.get(SAFETY_CHECKS_CONFIG_ARG) != "object"
    ):
        problems.append(
            f"check claims are backed by {SAFETY_CHECKS_TOOL}, which must be a catalog tool "
            f"with an object arg {SAFETY_CHECKS_CONFIG_ARG!r}"
        )
    return problems


def claim_table_problems(table: ClaimTable, catalog: Catalog) -> tuple[str, ...]:
    """Why ``table`` cannot be enforced with ``catalog``; empty when it can."""
    problems = _observation_problems(table, catalog)
    for claim_id, rule in table.items():
        for tool in rule.backed_by:
            spec = catalog.tools.get(tool)
            if spec is None:
                problems.append(f"claim {claim_id}: backed_by {tool!r} is not a catalog tool")
            elif spec.resource_arg is None or WRITE_GROUP not in catalog.group_closure(spec.group):
                problems.append(
                    f"claim {claim_id}: backed_by {tool!r} must be a {WRITE_GROUP} tool that "
                    "targets an environment"
                )
    return tuple(problems)


def load_claim_table(data: bytes, catalog: Catalog) -> ClaimTable:
    """Parse ``data`` and check it against ``catalog``; any defect raises ``ClaimTableError``."""
    table = parse_claim_table(data)
    problems = claim_table_problems(table, catalog)
    if problems:
        raise ClaimTableError(f"{CLAIMS_FILE}: {'; '.join(problems)}")
    return table


def reads_claims_fact(node: object) -> bool:
    """Whether Cedar policy JSON (EST) reads ``context.unbacked_claims`` anywhere."""
    if isinstance(node, dict):
        if node.get("attr") == CLAIMS_FACT:
            return True
        return any(reads_claims_fact(value) for value in node.values())
    return isinstance(node, list) and any(reads_claims_fact(value) for value in node)
