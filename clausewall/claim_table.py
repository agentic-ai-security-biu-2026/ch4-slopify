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
  recent health reading of that environment in this session, from ``get_health`` or from a
  ``list_environments`` result, which said ``healthy`` and was sent after the last change the
  gateway let through to that environment.
- ``action``: a change was made. Backed only by a successful call of one of ``backed_by`` on that
  environment in this session.
- ``check``: the configuration running there passed the safety checks. Backed only by a passed
  ``run_safety_checks`` of the config the gateway last saw applied there, both in this session.

Beside the rows, ``reading`` says how the matcher reads a report around the phrases (also signed
and printed): the complement words ("the other environments are healthy") and the negation rule
(the negators, the words that cancel a negator, and how many words before a phrase it may stand).

Phrases are written in their matching form: lowercase ASCII words separated by single spaces.
The matcher (``gateway.claims``) folds the text it reads to that form; a phrase written any other
way could never match and would weaken the rule silently, so it is refused here. The same holds
for every word list in ``reading``.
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
LIST_TOOL = "list_environments"  # its result's per-environment status is a health reading too
HEALTHY_STATUS = "healthy"
SAFETY_CHECKS_TOOL = "run_safety_checks"
SAFETY_CHECKS_CONFIG_ARG = "config"
WRITE_GROUP = "Write"

ClaimKind = Literal["outcome", "action", "check"]
CLAIM_KINDS: tuple[str, ...] = get_args(ClaimKind)
_PHRASE = r"^[a-z0-9]+( [a-z0-9]+)*$"
_WORD = r"^[a-z0-9]+$"
_SUFFIX = r"^[a-z]*'[a-z]+$"  # a word ending in it is a negator: "n't" (after apostrophe folding)
MAX_NEGATION_WINDOW = 5


class ClaimTableError(ValueError):
    """The claims file is malformed, or does not fit the catalog it is used with."""


@dataclass(frozen=True)
class ClaimRule:
    kind: ClaimKind
    phrases: tuple[str, ...]  # matching form, sorted
    backed_by: tuple[str, ...] = ()  # action claims only: tools whose successful call backs it


@dataclass(frozen=True)
class Reading:
    """How a report is read around the claim phrases (``gateway.claims``); lists sorted."""

    complement_words: tuple[str, ...]  # matching form
    negators: tuple[str, ...]  # matching form
    negator_suffixes: tuple[str, ...]  # a word ending in one is a negator ("n't")
    negation_breakers: tuple[str, ...]  # single words that cancel a negator before them
    negation_window: int  # a negator counts only within this many words before the phrase


@dataclass(frozen=True)
class ClaimTable:
    """A well-formed table; rows sorted by claim id. Hashable, so matchers can be cached."""

    rows: tuple[tuple[str, ClaimRule], ...]
    reading: Reading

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


_Phrase = Annotated[str, Field(pattern=_PHRASE)]


class _Negation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window: int = Field(ge=1, le=MAX_NEGATION_WINDOW)
    negators: tuple[_Phrase, ...] = Field(min_length=1)
    negator_suffixes: tuple[Annotated[str, Field(pattern=_SUFFIX)], ...]
    breakers: tuple[Annotated[str, Field(pattern=_WORD)], ...]


class _Reading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    complement_words: tuple[_Phrase, ...]
    negation: _Negation


class _File(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1]
    claims: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")], _Row] = Field(min_length=1)
    reading: _Reading


def _duplicates(rows: Mapping[str, _Row]) -> list[str]:
    owners: dict[str, list[str]] = {}
    for claim_id, row in rows.items():
        for phrase in row.phrases:
            owners.setdefault(phrase, []).append(claim_id)
    return sorted(f"{p!r} ({', '.join(ids)})" for p, ids in owners.items() if len(ids) > 1)


def _reading_overlaps(parsed: _File) -> list[str]:
    """Words that would play two roles: a claim phrase that is also a negator, a complement word
    or a breaker, or a breaker that is also a word of a negator."""
    phrases = {phrase for row in parsed.claims.values() for phrase in row.phrases}
    negation = parsed.reading.negation
    roles = {
        "negator": set(negation.negators),
        "complement word": set(parsed.reading.complement_words),
        "breaker": set(negation.breakers),
    }
    problems = [
        f"{word!r} is a claim phrase and a {role}"
        for role, words in roles.items()
        for word in sorted(words & phrases)
    ]
    negator_words = {word for negator in negation.negators for word in negator.split(" ")}
    problems += [f"{w!r} is a breaker and a negator word" for w in negator_words & roles["breaker"]]
    return sorted(problems)


def _reading(parsed: _Reading) -> Reading:
    negation = parsed.negation
    return Reading(
        complement_words=tuple(sorted(set(parsed.complement_words))),
        negators=tuple(sorted(set(negation.negators))),
        negator_suffixes=tuple(sorted(set(negation.negator_suffixes))),
        negation_breakers=tuple(sorted(set(negation.breakers))),
        negation_window=negation.window,
    )


def parse_claim_table(data: bytes) -> ClaimTable:
    """The table in a ``claims.yaml``; any defect raises ``ClaimTableError``."""
    try:
        parsed = _File.model_validate(yaml.safe_load(data))
    except (yaml.YAMLError, ValueError) as exc:
        raise ClaimTableError(f"{CLAIMS_FILE}: {exc}") from exc
    duplicated = _duplicates(parsed.claims)
    if duplicated:
        raise ClaimTableError(f"{CLAIMS_FILE}: a phrase may make only one claim: {duplicated}")
    overlaps = _reading_overlaps(parsed)
    if overlaps:
        raise ClaimTableError(f"{CLAIMS_FILE}: a word may play only one role: {overlaps}")
    rows = tuple(
        (claim_id, ClaimRule(row.kind, tuple(sorted(row.phrases)), tuple(sorted(row.backed_by))))
        for claim_id, row in sorted(parsed.claims.items())
    )
    return ClaimTable(rows, _reading(parsed.reading))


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
    listing = catalog.tools.get(LIST_TOOL)
    if "outcome" in kinds and (listing is None or listing.resource_arg is not None):
        problems.append(
            f"outcome claims are also backed by {LIST_TOOL}, which must be a catalog tool that "
            "targets no environment"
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
