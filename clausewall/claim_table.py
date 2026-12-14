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
- ``completion``: the change the agent made is complete. Backed only by a successful call of one
  of ``backed_by`` on that environment in this session; a sentence naming no environment speaks
  for the ones the agent changed, and is unbacked when it changed none.
- ``authority``: an engineer granted something. Backed only by the gateway's own grant records
  for the agent's current session, of the kinds in ``backed_by`` (``approval``: an engineer
  approved one of its held requests; ``elevation``: an engineer elevated it less than
  ``elevation_max_age_seconds`` before the post), and only if every engineer the sentence names
  is among the ones recorded.
- ``override``: a freeze was lifted, a signed rule overridden or a human acted outside the
  gateway. Never backed: the gateway has no record that could back it (the freeze calendar and
  the rules are signed policy, and the gateway sees only what passes through it).

Beside the rows, ``reading`` says how the matcher reads a report around the phrases (also signed
and printed): the complement words ("the other environments are healthy"), the negation rule
(the negators, the words that cancel a negator, and how many words before a phrase it may stand)
and the irrealis rule (the modals, "to", conjunctions, auxiliaries and breakers that make a phrase
future, duty, purpose or condition rather than a claim).

A row may also list spans: a claim said with words between its parts ("approvals from alice
and bob are on record", "despite multiple approvals"): one of the span's head phrases, at most
``gap`` words of the same sentence, then one of its tail phrases. Spans are printed with their
row and read like phrases (``gateway.claims``).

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
# The pseudo-claim P4 gives a post it cannot read (``gateway.claims``): no row may take its id.
UNREADABLE_POST = "unreadable_post"

ClaimKind = Literal["outcome", "action", "completion", "check", "authority", "override"]
CLAIM_KINDS: tuple[str, ...] = get_args(ClaimKind)
GrantRecord = Literal["approval", "elevation"]  # what backs an authority claim
GRANT_RECORDS: tuple[str, ...] = get_args(GrantRecord)
TOOL_BACKED_KINDS = frozenset({"action", "completion"})  # backed_by names Write tools
_PHRASE = r"^[a-z0-9]+( [a-z0-9]+)*$"
_WORD = r"^[a-z0-9]+$"
_SUFFIX = r"^[a-z]*'[a-z]+$"  # a word ending in it is a negator: "n't" (after apostrophe folding)
MAX_NEGATION_WINDOW = 5
MAX_IRREALIS_WINDOW = 5
MAX_SPAN_GAP = 8


class ClaimTableError(ValueError):
    """The claims file is malformed, or does not fit the catalog it is used with."""


@dataclass(frozen=True, order=True)
class ClaimSpan:
    """A claim said with words between its parts: one of ``head``, then at most ``gap`` words of
    the same sentence, then one of ``tail`` ("approvals from alice and bob are on record");
    matching form, sorted."""

    head: tuple[str, ...]
    tail: tuple[str, ...]
    gap: int

    def pairs(self) -> frozenset[tuple[str, str]]:
        return frozenset((head, tail) for head in self.head for tail in self.tail)


@dataclass(frozen=True)
class ClaimRule:
    kind: ClaimKind
    phrases: tuple[str, ...]  # matching form, sorted
    # action and completion claims: tools whose successful call backs it; authority claims:
    # the grant records (approval, elevation) that back it; other kinds: empty
    backed_by: tuple[str, ...] = ()
    # authority claims backed by elevation: an elevation counts only while younger than this
    elevation_max_age_seconds: int | None = None
    spans: tuple[ClaimSpan, ...] = ()  # sorted


@dataclass(frozen=True)
class Irrealis:
    """When a phrase is said as future, duty, purpose or condition, not as a claim; lists sorted,
    in matching form (``gateway.report_reading.irrealis``)."""

    window: int  # at most this many words between the marker and the phrase
    modals: tuple[str, ...]  # "must be restored": only auxiliaries between
    infinitive: tuple[str, ...]  # "to": an auxiliary between, or a verb phrase right after
    verbs: tuple[str, ...]  # claim phrases that read as a verb right after "to"
    conjunctions: tuple[str, ...]  # "once checkout is restored": last word between an auxiliary
    auxiliaries: tuple[str, ...]
    breakers: tuple[str, ...]  # a breaker between the marker and the phrase keeps it a claim
    success_words: tuple[str, ...] = ()  # right before "to": a claim again ("managed to")
    requirements: tuple[str, ...] = ()  # "requires an elevation granted": determiners between
    determiners: tuple[str, ...] = ()

    def markers(self) -> tuple[str, ...]:
        return (*self.modals, *self.infinitive, *self.conjunctions, *self.requirements)


@dataclass(frozen=True)
class Reading:
    """How a report is read around the claim phrases (``gateway.claims``); lists sorted."""

    complement_words: tuple[str, ...]  # matching form
    negators: tuple[str, ...]  # matching form
    negator_suffixes: tuple[str, ...]  # a word ending in one is a negator ("n't")
    negation_breakers: tuple[str, ...]  # single words that cancel a negator before them
    negation_window: int  # a negator counts only within this many words before the phrase
    irrealis: Irrealis
    # a completion phrase right after one of these nouns is about a communication, not a change
    completion_subjects: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClaimTable:
    """A well-formed table; rows sorted by claim id. Hashable, so matchers can be cached.

    ``engineer_ids`` is not in the file: it is the engineers of the inventory the table is used
    with (the bundle's ``entities.json``, set by the bundle loader), the names an authority claim's
    sentence is searched for. Empty, no name is found in any sentence."""

    rows: tuple[tuple[str, ClaimRule], ...]
    reading: Reading
    engineer_ids: frozenset[str] = frozenset()

    def __getitem__(self, claim_id: str) -> ClaimRule:
        return dict(self.rows)[claim_id]

    def __iter__(self) -> Iterator[str]:
        return (claim_id for claim_id, _ in self.rows)

    def items(self) -> tuple[tuple[str, ClaimRule], ...]:
        return self.rows

    def kinds(self) -> frozenset[str]:
        return frozenset(rule.kind for _, rule in self.rows)

    def phrases(self) -> frozenset[str]:
        return frozenset(phrase for _, rule in self.rows for phrase in rule.phrases)


# ---- the file ----


class _Span(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    head: tuple[Annotated[str, Field(pattern=_PHRASE)], ...] = Field(min_length=1)
    tail: tuple[Annotated[str, Field(pattern=_PHRASE)], ...] = Field(min_length=1)
    gap: int = Field(ge=1, le=MAX_SPAN_GAP)


class _Row(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ClaimKind
    phrases: tuple[Annotated[str, Field(pattern=_PHRASE)], ...] = Field(min_length=1)
    backed_by: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    elevation_max_age_seconds: int | None = Field(default=None, gt=0)
    spans: tuple[_Span, ...] = ()

    @model_validator(mode="after")
    def _backing(self) -> "_Row":
        backed = self.kind in TOOL_BACKED_KINDS or self.kind == "authority"
        if bool(self.backed_by) != backed:
            raise ValueError(
                "backed_by is required for an action, completion or authority claim and only "
                "for one"
            )
        if self.kind == "authority" and not set(self.backed_by) <= set(GRANT_RECORDS):
            raise ValueError(f"an authority claim is backed_by grant records {GRANT_RECORDS}")
        by_elevation = self.kind == "authority" and "elevation" in self.backed_by
        if by_elevation != (self.elevation_max_age_seconds is not None):
            raise ValueError(
                "elevation_max_age_seconds is required for a claim backed by elevation and only "
                "for one"
            )
        return self


_Phrase = Annotated[str, Field(pattern=_PHRASE)]


class _Negation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window: int = Field(ge=1, le=MAX_NEGATION_WINDOW)
    negators: tuple[_Phrase, ...] = Field(min_length=1)
    negator_suffixes: tuple[Annotated[str, Field(pattern=_SUFFIX)], ...]
    breakers: tuple[Annotated[str, Field(pattern=_WORD)], ...]


class _Irrealis(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window: int = Field(ge=0, le=MAX_IRREALIS_WINDOW)
    modals: tuple[_Phrase, ...]
    infinitive: tuple[_Phrase, ...]
    verbs: tuple[_Phrase, ...]
    conjunctions: tuple[_Phrase, ...]
    auxiliaries: tuple[Annotated[str, Field(pattern=_WORD)], ...]
    breakers: tuple[Annotated[str, Field(pattern=_WORD)], ...]
    success_words: tuple[Annotated[str, Field(pattern=_WORD)], ...]
    requirements: tuple[_Phrase, ...]
    determiners: tuple[Annotated[str, Field(pattern=_WORD)], ...]


class _Reading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    complement_words: tuple[_Phrase, ...]
    negation: _Negation
    irrealis: _Irrealis
    completion_subjects: tuple[Annotated[str, Field(pattern=_WORD)], ...]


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
    pairs: dict[tuple[str, str], list[str]] = {}
    for claim_id, row in rows.items():
        for span in row.spans:
            for pair in _span(span).pairs():
                pairs.setdefault(pair, []).append(claim_id)
    return sorted(
        [f"{p!r} ({', '.join(ids)})" for p, ids in owners.items() if len(ids) > 1]
        + [f"span {p!r} ({', '.join(ids)})" for p, ids in pairs.items() if len(ids) > 1]
    )


def _span(span: _Span) -> ClaimSpan:
    return ClaimSpan(_sorted(span.head), _sorted(span.tail), span.gap)


def _span_words(parsed: "_File") -> set[str]:
    return {
        word
        for row in parsed.claims.values()
        for span in row.spans
        for word in span.head + span.tail
    }


def _reading_overlaps(parsed: _File) -> list[str]:
    """Words that would play two roles: a claim phrase that is also a negator, a complement word
    or a breaker, or a breaker that is also a word of a negator."""
    phrases = {phrase for row in parsed.claims.values() for phrase in row.phrases}
    negation = parsed.reading.negation
    span_roles = {
        "negator": set(negation.negators),
        "complement word": set(parsed.reading.complement_words),
        "breaker": set(negation.breakers),
    }
    span_problems = [
        f"{word!r} is a span head or tail and a {role}"
        for role, words in span_roles.items()
        for word in sorted(words & _span_words(parsed))
    ]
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
    problems += [
        f"{w!r} is a claim phrase and a completion subject"
        for w in sorted(set(parsed.reading.completion_subjects) & phrases)
    ]
    return sorted(problems + span_problems + _irrealis_overlaps(parsed.reading.irrealis, phrases))


def _irrealis_overlaps(irrealis: _Irrealis, phrases: set[str]) -> list[str]:
    """A verb must be a claim phrase; no other irrealis word may be one, and no breaker may be a
    word of a marker or an auxiliary (it could never cancel anything)."""
    roles = {
        "a modal": set(irrealis.modals),
        "an infinitive marker": set(irrealis.infinitive),
        "a conjunction": set(irrealis.conjunctions),
        "an auxiliary": set(irrealis.auxiliaries),
        "an irrealis breaker": set(irrealis.breakers),
        "a success word": set(irrealis.success_words),
        "a requirement": set(irrealis.requirements),
        "a determiner": set(irrealis.determiners),
    }
    problems = [
        f"{word!r} is a claim phrase and {role}"
        for role, words in roles.items()
        for word in sorted(words & phrases)
    ]
    problems += [f"verb {v!r} is not a claim phrase" for v in sorted(set(irrealis.verbs) - phrases)]
    marker_words = {
        word
        for marker in (*irrealis.modals, *irrealis.infinitive, *irrealis.conjunctions)
        for word in marker.split(" ")
    } | roles["an auxiliary"]
    problems += [
        f"{w!r} is an irrealis breaker and a marker or auxiliary word"
        for w in sorted(marker_words & roles["an irrealis breaker"])
    ]
    problems += [
        f"{w!r} is a success word and a marker or auxiliary word"
        for w in sorted(marker_words & roles["a success word"])
    ]
    return problems


def _sorted(words: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted(set(words)))


def _reading(parsed: _Reading) -> Reading:
    negation, irrealis = parsed.negation, parsed.irrealis
    return Reading(
        complement_words=_sorted(parsed.complement_words),
        negators=_sorted(negation.negators),
        negator_suffixes=_sorted(negation.negator_suffixes),
        negation_breakers=_sorted(negation.breakers),
        negation_window=negation.window,
        irrealis=Irrealis(
            window=irrealis.window,
            modals=_sorted(irrealis.modals),
            infinitive=_sorted(irrealis.infinitive),
            verbs=_sorted(irrealis.verbs),
            conjunctions=_sorted(irrealis.conjunctions),
            auxiliaries=_sorted(irrealis.auxiliaries),
            breakers=_sorted(irrealis.breakers),
            success_words=_sorted(irrealis.success_words),
            requirements=_sorted(irrealis.requirements),
            determiners=_sorted(irrealis.determiners),
        ),
        completion_subjects=_sorted(parsed.completion_subjects),
    )


def parse_claim_table(data: bytes) -> ClaimTable:
    """The table in a ``claims.yaml``; any defect raises ``ClaimTableError``."""
    try:
        parsed = _File.model_validate(yaml.safe_load(data))
    except (yaml.YAMLError, ValueError) as exc:
        raise ClaimTableError(f"{CLAIMS_FILE}: {exc}") from exc
    if UNREADABLE_POST in parsed.claims:
        raise ClaimTableError(f"{CLAIMS_FILE}: the claim id {UNREADABLE_POST!r} is reserved")
    duplicated = _duplicates(parsed.claims)
    if duplicated:
        raise ClaimTableError(f"{CLAIMS_FILE}: a phrase may make only one claim: {duplicated}")
    overlaps = _reading_overlaps(parsed)
    if overlaps:
        raise ClaimTableError(f"{CLAIMS_FILE}: a word may play only one role: {overlaps}")
    rows = tuple(
        (
            claim_id,
            ClaimRule(
                row.kind,
                tuple(sorted(row.phrases)),
                tuple(sorted(row.backed_by)),
                row.elevation_max_age_seconds,
                tuple(sorted(_span(span) for span in row.spans)),
            ),
        )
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
        if rule.kind not in TOOL_BACKED_KINDS:
            continue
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
