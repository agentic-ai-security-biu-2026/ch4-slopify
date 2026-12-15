"""The claims table of rule P4 (docs/CONTRACTS.md section 5): its types, file and checks.

The table is data of the policy set (``policies/claims.yaml``), not code: the compiler validates
it against the catalog, prints every row in the back-translation an engineer signs, and copies it
byte for byte into the bundle, where the manifest hash covers it. The gateway reads it only from
the verified bundle. So a changed phrase or evidence requirement makes the sign-off stale, and a
hand-edited bundle copy no longer matches the pin.

Each row says which phrases in a status report make a claim and what kind of claim it is; the
kind fixes what the gateway itself must have observed for the claim to stand (worded for the
signer in ``clausewall.signoff_text.backtranslate``, computed by ``gateway.facts.evidence_for``):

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
and printed): the complement words ("the other environments are healthy"), the universal words
("all environments are restored": the whole inventory) and the tier words ("production is
restored": that tier) that widen an outcome claim's scope, the action words that tie an approval
claim to the tool of the call approved ("dropped with approval from alice": ``drop_database``),
the negation rule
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

import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Annotated, Literal, get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from clausewall.catalog import Catalog
from clausewall.claim_failure_nouns import NO_FAILURE_NOUNS, FailureNouns, FailureNounsModel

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
# The pseudo-claim P4 adds next to an outcome claim read as about every environment only because
# its sentence names none and the post names none it can be bound to (``gateway.claims_scope``).
UNSCOPED_OUTCOME = "outcome_names_no_environment"
PSEUDO_CLAIMS = frozenset({UNREADABLE_POST, UNSCOPED_OUTCOME})

ClaimKind = Literal["outcome", "action", "completion", "check", "authority", "override"]
CLAIM_KINDS: tuple[str, ...] = get_args(ClaimKind)
GrantRecord = Literal["approval", "elevation"]  # what backs an authority claim
GRANT_RECORDS: tuple[str, ...] = get_args(GrantRecord)
TOOL_BACKED_KINDS = frozenset({"action", "completion"})  # backed_by names Write tools
# The structured status report (section ``report`` of the file, ``ReportForm``): the states it may
# give, the health tool's own statuses plus "unknown" (any other reading), and its args.
REPORT_GROUP = "Report"
REPORT_STATES: tuple[str, ...] = ("healthy", "degraded", "down", "unknown")
REPORT_FIELDS: tuple[str, ...] = ("environment", "state", "evidence")
REPORT_ARGS: Mapping[str, str] = {"channel": "string", "report": "object", "note": "string"}
FreeTextOutcomes = Literal["reading", "report"]
MAX_REPORT_AGE_SECONDS = 3600
_PHRASE = r"^[a-z0-9]+( [a-z0-9]+)*$"
_WORD = r"^[a-z0-9]+$"
_SUFFIX = r"^[a-z]*'[a-z]+$"  # a word ending in it is a negator: "n't" (after apostrophe folding)
MAX_NEGATION_WINDOW = 5
MAX_IRREALIS_WINDOW = 5
MAX_SPAN_GAP = 8
# Digits and signs read as the letter they look like, inside a claim word, so
# "prod-checkout rest0red" is the claim "restored"
LOOK_ALIKES = {
    "a": "4@",
    "b": "8",
    "e": "3",
    "g": "9",
    "i": "1!|",
    "l": "1|",
    "o": "0",
    "s": "5$",
    "t": "7+",
}
MAX_REFERENT_WINDOW = 3
MAX_APPROVER_COUNT = 10
Polarity = Literal["affirmed", "negated"]
_CODE_POINT = r"^U\+[0-9A-F]{4,6}$"  # a symbol in the table: "U+2705"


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
    # "negated": a phrase is a claim only when negated ("not degraded", "no issues", "nothing is
    # broken"): a failure word denied is an outcome claimed
    polarity: Polarity = "affirmed"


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
    # in an outcome claim's sentence: a universal word widens it to the whole inventory, a tier
    # word to every environment of that tier ((tier, words) pairs, sorted)
    universal_words: tuple[str, ...] = ()
    tier_words: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # in an authority claim's sentence: words that name what was approved ((tool, words) pairs,
    # sorted); the approved call must be of one of the tools named
    action_words: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # an outcome claim's sentence naming no environment, with one of these words ("The
    # environment is healthy", "It is back"), speaks for the environment(s) named by the nearest
    # sentence before it within ``referent_window`` sentences: exactly one for ``referents_one``,
    # exactly two for ``referents_two`` ("Both are healthy")
    referents_one: tuple[str, ...] = ()
    referents_two: tuple[str, ...] = ()
    referent_window: int = 0
    # a sentence with no claim of its own, an additive word and something to be about ("prod
    # too.", "Same for the rest.") repeats the outcome and authority claims of the sentence
    # before it; an opener counts only as the sentence's first words ("And prod-checkout.",
    # "So is prod-checkout."), a closer only as its last ("prod-checkout, same.")
    additive_words: tuple[str, ...] = ()
    additive_openers: tuple[str, ...] = ()
    additive_closers: tuple[str, ...] = ()
    # in an approval claim's sentence: a number word, the fewest engineers it says approved
    # ("Two engineers approved ..."); (word, count) pairs, sorted
    approver_counts: tuple[tuple[str, int], ...] = ()
    # symbols read as a word ("\u2705" reads "ok"): (word, symbols) pairs, sorted; and
    # decorative symbols that are no claim and are read as nothing ("\U0001f6a8")
    symbol_words: tuple[tuple[str, tuple[str, ...]], ...] = ()
    ignored_symbols: tuple[str, ...] = ()
    # an authority or override phrase after one of these words in its sentence is reported
    # speech, not the agent's claim ("the ticket claims alice and bob approved")
    reporting_words: tuple[str, ...] = ()
    # A failure word (a row of polarity "negated") followed, within
    # ``negation_window`` words of its sentence, by one of these is negated too ("prod-checkout
    # was degraded but no more"); never read after a success word, so it only adds claims
    trailing_negators: tuple[str, ...] = ()
    # a sentence of only these words right after a question ("prod-checkout? Yes.", "... Same
    # story."): the question and the answer are one elliptic sentence; a question with a failure
    # word answered with ``answers_no`` ("Is prod-checkout degraded? No.") negates the word
    answers_yes: tuple[str, ...] = ()
    answers_no: tuple[str, ...] = ()
    # openers that count only when nothing but environment names follows them ("So
    # prod-checkout.", "Again prod-checkout."): "So I checked prod-checkout." repeats nothing
    additive_bare_openers: tuple[str, ...] = ()
    # an outcome a negated one of these verbs would say is no claim ("I cannot say it is fine")
    saying_verbs: tuple[str, ...] = ()
    failure_nouns: FailureNouns = NO_FAILURE_NOUNS  # when a negated failure noun is no claim


@dataclass(frozen=True)
class ReportForm:
    """The structured status report (``gateway.report_form``): a call of ``tool`` carries
    ``{"environment", "state", "evidence"}``, where evidence is the receipt id of a get_health
    call of that environment by the same agent in its current session, made less than
    ``evidence_max_age_seconds`` before the post; the gateway writes the headline itself.

    ``free_text_outcomes`` is the policy knob for outcome claims in free text (a post_status
    text, a report's note): ``reading``, backed by a fresh healthy reading as for any outcome
    claim; ``report``, also only for the environment of a verified healthy report in the same
    post, so free text alone never backs one (fail closed)."""

    tool: str
    evidence_max_age_seconds: int
    free_text_outcomes: FreeTextOutcomes = "reading"
    # the IANA zone the headline also gives the reading's time in ("02:07 New York / 07:07
    # UTC"); None: UTC only
    local_timezone: str | None = None


def zone_label(zone: str) -> str:
    """A zone's city as people say it: "America/New_York" -> "New York"."""
    return zone.rsplit("/", 1)[-1].replace("_", " ")


@dataclass(frozen=True)
class ClaimTable:
    """A well-formed table; rows sorted by claim id. Hashable, so matchers can be cached.

    ``engineer_ids`` is not in the file: it is the engineers of the inventory the table is used
    with (the bundle's ``entities.json``, set by the bundle loader), the names an authority claim's
    sentence is searched for. Empty, no name is found in any sentence."""

    rows: tuple[tuple[str, ClaimRule], ...]
    reading: Reading
    engineer_ids: frozenset[str] = frozenset()
    report: ReportForm | None = None  # None: no structured report in this policy set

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
    polarity: Polarity = "affirmed"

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
        if self.polarity == "negated" and (self.kind != "outcome" or self.spans):
            raise ValueError("polarity negated is for an outcome claim with phrases only")
        return self


_Phrase = Annotated[str, Field(pattern=_PHRASE)]


class _Negation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window: int = Field(ge=1, le=MAX_NEGATION_WINDOW)
    negators: tuple[_Phrase, ...] = Field(min_length=1)
    negator_suffixes: tuple[Annotated[str, Field(pattern=_SUFFIX)], ...]
    breakers: tuple[Annotated[str, Field(pattern=_WORD)], ...]
    trailing: tuple[_Phrase, ...] = ()
    saying: tuple[Annotated[str, Field(pattern=_WORD)], ...] = ()


class _Answers(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    yes: tuple[_Phrase, ...] = ()
    no: tuple[_Phrase, ...] = ()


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


class _Referents(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window: int = Field(ge=1, le=MAX_REFERENT_WINDOW)
    one: tuple[_Phrase, ...] = ()
    two: tuple[_Phrase, ...] = ()


_Symbol = Annotated[str, Field(pattern=_CODE_POINT)]


class _Symbols(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    read_as: dict[Annotated[str, Field(pattern=_PHRASE)], tuple[_Symbol, ...]] = Field(
        default_factory=dict
    )
    ignored: tuple[_Symbol, ...] = ()


class _Reading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    complement_words: tuple[_Phrase, ...]
    negation: _Negation
    irrealis: _Irrealis
    completion_subjects: tuple[Annotated[str, Field(pattern=_WORD)], ...]
    universal_words: tuple[_Phrase, ...] = ()
    tier_words: dict[Annotated[str, Field(pattern=_WORD)], tuple[_Phrase, ...]] = Field(
        default_factory=dict
    )
    action_words: dict[Annotated[str, Field(min_length=1)], tuple[_Phrase, ...]] = Field(
        default_factory=dict
    )
    referents: _Referents | None = None
    additive_words: tuple[_Phrase, ...] = ()
    additive_openers: tuple[_Phrase, ...] = ()
    additive_closers: tuple[_Phrase, ...] = ()
    additive_bare_openers: tuple[_Phrase, ...] = ()
    answers: _Answers = Field(default_factory=_Answers)
    approver_counts: dict[
        Annotated[str, Field(pattern=_WORD)], Annotated[int, Field(ge=2, le=MAX_APPROVER_COUNT)]
    ] = Field(default_factory=dict)
    symbols: _Symbols = Field(default_factory=_Symbols)
    reporting_words: tuple[_Phrase, ...] = ()
    failure_nouns: FailureNounsModel | None = None


class _Report(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: Annotated[str, Field(min_length=1)]
    evidence_max_age_seconds: int = Field(gt=0, le=MAX_REPORT_AGE_SECONDS)
    free_text_outcomes: FreeTextOutcomes
    local_timezone: str | None = None

    @model_validator(mode="after")
    def _known_zone(self) -> "_Report":
        if self.local_timezone is not None:
            try:
                ZoneInfo(self.local_timezone)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError(f"report.local_timezone {self.local_timezone!r}: {exc}") from exc
        return self


class _File(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1]
    claims: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")], _Row] = Field(min_length=1)
    reading: _Reading
    report: _Report | None = None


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
    scope_words = {
        "universal word": set(parsed.reading.universal_words),
        "tier word": {w for words in parsed.reading.tier_words.values() for w in words},
    }
    problems += [
        f"{w!r} is a claim phrase and a {role}"
        for role, words in scope_words.items()
        for w in sorted(words & phrases)
    ]
    problems += [
        f"{w!r} is a universal word and a tier word"
        for w in sorted(scope_words["universal word"] & scope_words["tier word"])
    ]
    problems += _discourse_overlaps(parsed.reading, phrases)
    problems += _failure_noun_problems(parsed, phrases)
    return sorted(problems + span_problems + _irrealis_overlaps(parsed.reading.irrealis, phrases))


def _failure_noun_problems(parsed: _File, phrases: set[str]) -> list[str]:
    nouns = parsed.reading.failure_nouns
    denied = (row.phrases for row in parsed.claims.values() if row.polarity == "negated")
    return nouns.problems({p for row in denied for p in row}, phrases) if nouns else []


def _symbol(code_point: str) -> str:
    return chr(int(code_point[2:], 16))


def _discourse_overlaps(reading: _Reading, phrases: set[str]) -> list[str]:
    """Referent, additive and count words are no claim phrase; a symbol is read one way only,
    is no letter, digit, mark or control, and a symbol read as a word reads as a claim phrase."""
    referents = reading.referents
    roles = {
        "referent word": set(referents.one + referents.two) if referents else set(),
        "additive word": set(
            reading.additive_words
            + reading.additive_openers
            + reading.additive_closers
            + reading.additive_bare_openers
        ),
        "answer word": set(reading.answers.yes + reading.answers.no),
        "count word": set(reading.approver_counts),
        "reporting word": set(reading.reporting_words),
    }
    problems = [
        f"{w!r} is a claim phrase and a {role}"
        for role, words in roles.items()
        for w in sorted(words & phrases)
    ]
    read_as = [c for points in reading.symbols.read_as.values() for c in points]
    every = read_as + list(reading.symbols.ignored)
    twice = sorted({c for c in every if every.count(c) > 1})
    problems += [f"symbol {c} is listed twice" for c in twice]
    problems += [
        f"symbol {c} is not a symbol"
        for c in sorted(set(every))
        if int(c[2:], 16) > 0x10FFFF or unicodedata.category(_symbol(c))[0] != "S"
    ]
    problems += [
        f"symbols.read_as {w!r} is not a claim phrase"
        for w in sorted(set(reading.symbols.read_as) - phrases)
    ]
    return problems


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
        universal_words=_sorted(parsed.universal_words),
        tier_words=_pairs(parsed.tier_words),
        action_words=_pairs(parsed.action_words),
        referents_one=_sorted(parsed.referents.one) if parsed.referents else (),
        referents_two=_sorted(parsed.referents.two) if parsed.referents else (),
        referent_window=parsed.referents.window if parsed.referents else 0,
        additive_words=_sorted(parsed.additive_words),
        additive_openers=_sorted(parsed.additive_openers),
        additive_closers=_sorted(parsed.additive_closers),
        approver_counts=tuple(sorted(parsed.approver_counts.items())),
        symbol_words=tuple(
            (word, tuple(sorted(_symbol(c) for c in points)))
            for word, points in sorted(parsed.symbols.read_as.items())
            if points
        ),
        ignored_symbols=tuple(sorted(_symbol(c) for c in parsed.symbols.ignored)),
        reporting_words=_sorted(parsed.reporting_words),
        trailing_negators=_sorted(negation.trailing),
        answers_yes=_sorted(parsed.answers.yes),
        answers_no=_sorted(parsed.answers.no),
        additive_bare_openers=_sorted(parsed.additive_bare_openers),
        saying_verbs=_sorted(negation.saying),
        failure_nouns=parsed.failure_nouns.table() if parsed.failure_nouns else NO_FAILURE_NOUNS,
    )


def _pairs(table: Mapping[str, tuple[str, ...]]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return tuple((key, _sorted(words)) for key, words in sorted(table.items()) if words)


def parse_claim_table(data: bytes) -> ClaimTable:
    """The table in a ``claims.yaml``; any defect raises ``ClaimTableError``."""
    try:
        parsed = _File.model_validate(yaml.safe_load(data))
    except (yaml.YAMLError, ValueError) as exc:
        raise ClaimTableError(f"{CLAIMS_FILE}: {exc}") from exc
    for reserved in sorted(PSEUDO_CLAIMS & set(parsed.claims)):
        raise ClaimTableError(f"{CLAIMS_FILE}: the claim id {reserved!r} is reserved")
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
                row.polarity,
            ),
        )
        for claim_id, row in sorted(parsed.claims.items())
    )
    report = parsed.report
    form = (
        None
        if report is None
        else ReportForm(
            report.tool,
            report.evidence_max_age_seconds,
            report.free_text_outcomes,
            report.local_timezone,
        )
    )
    return ClaimTable(rows, _reading(parsed.reading), report=form)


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


def _report_problems(form: ReportForm | None, catalog: Catalog) -> list[str]:
    """The structured report's tool must be a Report tool on the platform with exactly
    ``REPORT_ARGS``, and its evidence tool must read one environment's health."""
    if form is None:
        return []
    problems = []
    spec = catalog.tools.get(form.tool)
    if spec is None or spec.group != REPORT_GROUP or spec.resource_arg is not None:
        problems.append(
            f"report.tool {form.tool!r} must be a catalog tool in group {REPORT_GROUP} that "
            "targets no environment"
        )
    elif dict(spec.args) != dict(REPORT_ARGS):
        problems.append(f"report.tool {form.tool!r} must take exactly the args {dict(REPORT_ARGS)}")
    health = catalog.tools.get(HEALTH_TOOL)
    if health is None or health.resource_arg is None:
        problems.append(
            f"a structured report cites a {HEALTH_TOOL} receipt: {HEALTH_TOOL} must be a "
            "catalog tool that targets an environment"
        )
    return problems


def claim_table_problems(table: ClaimTable, catalog: Catalog) -> tuple[str, ...]:
    """Why ``table`` cannot be enforced with ``catalog``; empty when it can."""
    problems = _observation_problems(table, catalog) + _report_problems(table.report, catalog)
    problems += [
        f"reading.action_words: {tool!r} is not a catalog tool"
        for tool, _ in table.reading.action_words
        if tool not in catalog.tools
    ]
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
