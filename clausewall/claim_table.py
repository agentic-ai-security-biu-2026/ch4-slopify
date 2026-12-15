"""The file of rule P4's claims table (``policies/claims.yaml``): parsed, checked for words that
play two roles, and checked against the catalog. What the table means is in ``claim_types``,
whose names are exported here too.

Phrases are written in their matching form: lowercase ASCII words separated by single spaces. A
phrase written any other way could never match and would weaken the rule silently, so it is
refused here. The same holds for every word list in ``reading``.
"""

import unicodedata
from collections.abc import Mapping
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from clausewall.catalog import Catalog
from clausewall.claim_failure_nouns import NO_FAILURE_NOUNS, FailureNounsModel
from clausewall.claim_statements import NO_STATEMENTS, StatementsModel
from clausewall.claim_types import (
    CHANNEL_ARG,
    CLAIM_KINDS,
    CLAIMS_FACT,
    CLAIMS_FILE,
    GRANT_RECORDS,
    HEALTH_TOOL,
    HEALTHY_STATUS,
    LIST_TOOL,
    LOOK_ALIKES,
    MAX_APPROVER_COUNT,
    MAX_IRREALIS_WINDOW,
    MAX_NEGATION_WINDOW,
    MAX_REFERENT_WINDOW,
    MAX_REPORT_AGE_SECONDS,
    MAX_SPAN_GAP,
    POST_ARGS,
    POST_TOOL,
    PSEUDO_CLAIMS,
    REPORT_ARGS,
    REPORT_FIELDS,
    REPORT_GROUP,
    REPORT_STATES,
    SAFETY_CHECKS_CONFIG_ARG,
    SAFETY_CHECKS_TOOL,
    TOOL_BACKED_KINDS,
    UNREADABLE_POST,
    UNSCOPED_OUTCOME,
    WRITE_GROUP,
    ChannelRoutes,
    ClaimKind,
    ClaimRule,
    ClaimSpan,
    ClaimTable,
    ClaimTableError,
    FreeTextOutcomes,
    Irrealis,
    Polarity,
    Reading,
    ReportForm,
    reads_claims_fact,
    zone_label,
)

__all__ = [
    "CLAIMS_FACT",
    "CLAIMS_FILE",
    "CLAIM_KINDS",
    "HEALTHY_STATUS",
    "HEALTH_TOOL",
    "LIST_TOOL",
    "LOOK_ALIKES",
    "REPORT_ARGS",
    "REPORT_FIELDS",
    "REPORT_STATES",
    "SAFETY_CHECKS_TOOL",
    "TOOL_BACKED_KINDS",
    "UNREADABLE_POST",
    "UNSCOPED_OUTCOME",
    "ClaimRule",
    "ClaimSpan",
    "ClaimTable",
    "ClaimTableError",
    "Irrealis",
    "Reading",
    "ReportForm",
    "claim_table_problems",
    "load_claim_table",
    "parse_claim_table",
    "reads_claims_fact",
    "zone_label",
]

_PHRASE = r"^[a-z0-9]+( [a-z0-9]+)*$"
_WORD = r"^[a-z0-9]+$"
_SUFFIX = r"^[a-z]*'[a-z]+$"  # a word ending in it is a negator: "n't" (after apostrophe folding)
_CHANNEL = r"^#[a-z0-9][a-z0-9._-]{0,79}$"
_CODE_POINT = r"^U\+[0-9A-F]{4,6}$"  # a symbol in the table: "U+2705"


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
    statements: StatementsModel | None = None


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


_Channel = Annotated[str, Field(pattern=_CHANNEL)]


class _Channels(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    verified: tuple[_Channel, ...] = Field(min_length=1)
    notes: _Channel

    @model_validator(mode="after")
    def _apart(self) -> "_Channels":
        if self.notes in self.verified:
            raise ValueError(f"channels: the notes channel {self.notes!r} is also a verified one")
        return self


class _File(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1]
    claims: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")], _Row] = Field(min_length=1)
    reading: _Reading
    report: _Report | None = None
    channels: _Channels | None = None

    @model_validator(mode="after")
    def _headlines_exist(self) -> "_File":
        if self.channels is not None and self.report is None:
            raise ValueError("channels needs the section report: only its headlines are verified")
        return self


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
    if parsed.reading.statements is not None:
        problems += parsed.reading.statements.problems(phrases, set(negation.negators))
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
        statements=parsed.statements.table() if parsed.statements else NO_STATEMENTS,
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
    channels = parsed.channels
    routes = None if channels is None else ChannelRoutes(_sorted(channels.verified), channels.notes)
    return ClaimTable(rows, _reading(parsed.reading), report=form, channels=routes)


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


def _channel_problems(table: ClaimTable, catalog: Catalog) -> list[str]:
    """Every way to write to a channel is one the gateway routes: the free-text post and the
    structured report. Any other tool that takes a channel, or reports, is refused."""
    if table.channels is None:
        return []
    problems = []
    post = catalog.tools.get(POST_TOOL)
    if post is None or post.resource_arg is not None or dict(post.args) != dict(POST_ARGS):
        problems.append(f"{POST_TOOL} must target no environment and take exactly {POST_ARGS}")
    routed = {POST_TOOL, table.report.tool if table.report else POST_TOOL}
    problems += [
        f"{name!r} can write to a channel, and the gateway does not route it"
        for name, spec in sorted(catalog.tools.items())
        if name not in routed
        and (CHANNEL_ARG in spec.args or REPORT_GROUP in catalog.group_closure(spec.group))
    ]
    return problems


def claim_table_problems(table: ClaimTable, catalog: Catalog) -> tuple[str, ...]:
    """Why ``table`` cannot be enforced with ``catalog``; empty when it can."""
    problems = _observation_problems(table, catalog) + _report_problems(table.report, catalog)
    problems += _channel_problems(table, catalog)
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
