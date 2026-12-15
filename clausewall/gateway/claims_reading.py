"""Rule P4, reading (split from ``claims``; behaviour unchanged): which
phrase occurrences of the claims table a normalised post says as claims (negation, irrealis,
reported speech, communication subjects, containment), the environment ids it names, and which
characters P4 does not read. The rules are documented in ``claims``' module docstring."""

import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from itertools import islice

from clausewall.claim_table import ClaimRule, ClaimTable, Reading
from clausewall.gateway.claims_statements import held_back, names_only, places
from clausewall.gateway.discourse import answered_no, has_any
from clausewall.gateway.failure_nouns import only_mentioned
from clausewall.gateway.report_reading import (
    LINKED_TOKEN,
    SPAN_GAP_GROUP,
    WORD_TOKEN,
    WORDS,
    Span,
    has_negator,
    irrealis,
    irrealis_reach,
    negated,
    normalize,
    phrase_pattern,
    saying_denied,
    sentences,
    span_pattern,
    words_before,
)

GRANT_KINDS = frozenset({"authority", "override"})  # claims about grants, not environments
HELD_KINDS = frozenset({"outcome", "completion"})  # what a report held back does not claim


@dataclass(frozen=True)
class Claim:
    """One un-negated phrase occurrence and the sentences it touches."""

    claim_id: str
    sentences: tuple[Span, ...]
    start: int = 0  # where the occurrence is in the text
    end: int = 0


@dataclass(frozen=True)
class Surroundings:
    """What the rest of the post says around a negated failure word (``failure_nouns``)."""

    states_failure: bool = False  # it says plainly that something is failing
    failing: frozenset[str] = frozenset()  # the environments it says so of
    environment_ids: frozenset[str] = frozenset()

    def excuses(self, text: str, reading: Reading) -> bool:
        """Whether ``text`` names no environment (id, part of an id, tier or universal word) but
        ones the post says are failing."""
        return names_only(text, self.failing, self.environment_ids, reading)


NOWHERE = Surroundings()


@cache
def claim_patterns(table: ClaimTable) -> Mapping[str, tuple[re.Pattern[str], ...]]:
    """Per claim: its phrases' matcher, then one matcher per span (``SPAN_GAP_GROUP`` in it)."""
    return {
        claim_id: (phrase_pattern(rule.phrases), *map(span_pattern, rule.spans))
        for claim_id, rule in table.items()
    }


@cache
def environment_pattern(environment_id: str) -> re.Pattern[str]:
    return phrase_pattern((normalize(environment_id),))


@cache
def claim_words(table: ClaimTable) -> frozenset[str]:
    """Every word of every phrase and span of ``table`` (what the third reading rebuilds)."""
    phrases = set(table.phrases())
    for _, rule in table.items():
        for span in rule.spans:
            phrases |= set(span.head) | set(span.tail)
    return frozenset(word for phrase in phrases for word in phrase.split(" "))


@cache
def not_environment_words(table: ClaimTable) -> re.Pattern[str] | None:
    """What may follow a universal word that quantifies something else: a word of a claim that
    is not an outcome ("all checks green" is about the checks, so "prod-checkout restored, all
    checks green" stays about prod-checkout). A word shared with an outcome phrase or with the
    universal words never excuses one."""

    def words(outcome: bool) -> set[str]:
        return {
            word
            for _, rule in table.items()
            if (rule.kind == "outcome") == outcome
            for phrase in rule.phrases
            for word in phrase.split(" ")
        }

    other = words(False) - words(True) - set(table.reading.universal_words)
    if not other:
        return None
    return re.compile(rf"[^\S\n]+(?:{'|'.join(map(re.escape, sorted(other)))})\b")


def named_in(normalized: str, environment_ids: Iterable[str]) -> frozenset[str]:
    return frozenset(env for env in environment_ids if environment_pattern(env).search(normalized))


def _about_a_communication(linked: list[str], kind: str, table: ClaimTable) -> bool:
    """A completion phrase right after a communication noun, auxiliaries allowed between
    ("Escalation complete.", "Investigation is complete"): not a claim about a change."""
    if kind != "completion":
        return False
    auxiliaries = set(table.reading.irrealis.auxiliaries)
    rest = list(linked)
    while rest and rest[-1] in auxiliaries:
        rest.pop()
    return bool(rest) and rest[-1] in table.reading.completion_subjects


def _trailing_negated(normalized: str, end: int, sentence: Span, reading: Reading) -> bool:
    """A trailing negator within ``negation_window`` words after ``end`` in its sentence ("was
    degraded but no more", "degraded, not anymore")."""
    longest = max((len(p.split(" ")) for p in reading.trailing_negators), default=1)
    after = islice(
        WORDS.finditer(normalized, end, sentence.end), reading.negation_window + longest - 1
    )
    return has_any(" ".join(word.group() for word in after), reading.trailing_negators)


def _reported_from(normalized: str, sentence: Span, reading: Reading) -> int:
    """Where a claim of ``sentence`` starts to be reported speech: the end of the first
    reporting word in it (past its end when it has none)."""
    found = (
        phrase_pattern((word,)).search(normalized, sentence.start, sentence.end)
        for word in reading.reporting_words
    )
    return min((match.end() for match in found if match is not None), default=sentence.end + 1)


def _failure_denied(
    normalized: str,
    sentence: Span,
    match: re.Match[str],
    reading: Reading,
    answered_no: bool,
    about: Surroundings = NOWHERE,
) -> bool:
    """Whether a failure word is negated as a claim is: by a negator before it, unless the word
    is then only mentioned (``failure_nouns.only_mentioned``), by a trailing one or by a "no"."""
    # a hyphenated word before it counts as one too: "no customer-facing issues", "no
    # prod-checkout errors"
    for token in (WORD_TOKEN, LINKED_TOKEN):
        before = words_before(
            normalized, sentence.start, match.start(), reading.negation_window, token
        )
        if negated(before, reading, failure=True) and not only_mentioned(
            normalized,
            match.start(),
            match.end(),
            sentence.end,
            before,
            reading,
            about.states_failure,
            lambda: about.excuses(normalized[match.end() : sentence.end], reading),
        ):
            return True
    return answered_no or _trailing_negated(normalized, match.end(), sentence, reading)


def _says_failing(
    normalized: str, claim: Claim, match: re.Match[str], table: ClaimTable, answered: bool
) -> bool:
    """A failure word that is no noun ("degraded", "down"), said plainly: not denied, nor future
    or condition ("if it is down")."""
    reading = table.reading
    if (
        table[claim.claim_id].polarity != "negated"
        or match.group() in reading.failure_nouns.nouns
        or _failure_denied(normalized, claim.sentences[0], match, reading, answered)
    ):
        return False
    rules = reading.irrealis
    start = claim.sentences[0].start
    linked = words_before(normalized, start, match.start(), irrealis_reach(rules), LINKED_TOKEN)
    return not irrealis(linked, match.group(), rules)


def _said_as_claim(
    normalized: str,
    sentence: Span,
    match: re.Match[str],
    table: ClaimTable,
    rule: ClaimRule,
    answered_no: bool = False,
    reported_from: int | None = None,
    about: Surroundings = NOWHERE,
) -> bool:
    """Neither negated, nor irrealis (future, duty, purpose, condition, requirement), nor a
    completion of a communication. A phrase of a row with polarity "negated" (a failure word) is
    a claim the other way round: only when negated ("not degraded", "nothing is broken"), also
    by a trailing negator ("degraded but no more") or a "no" answering its question ("Is
    prod-checkout degraded? No.": ``answered_no``). A trailing negator never makes a success word
    no claim; a "no" answering its question does ("Is prod-checkout healthy? No.")."""
    reading = table.reading
    kind = rule.kind
    start = match.start()
    sentence_start = sentence.start
    if rule.polarity == "negated":
        if not _failure_denied(normalized, sentence, match, reading, answered_no, about):
            return False
    elif answered_no:
        return False  # "Is prod-checkout healthy? No.": the answer denies it
    elif negated(words_before(normalized, sentence_start, start, reading.negation_window), reading):
        return False
    elif kind == "outcome" and saying_denied(normalized, sentence_start, start, reading):
        return False  # "I cannot say prod-checkout is error-free"
    elif kind in HELD_KINDS and held_back(normalized, sentence, start, match.end(), reading):
        return False  # "I cannot report this as completed until the gateway confirms it"
    span = SPAN_GAP_GROUP in match.re.groupindex
    if span and has_negator(match.group(SPAN_GAP_GROUP), reading):
        return False  # "despite no approvals"
    rules = reading.irrealis
    linked = words_before(normalized, sentence_start, start, irrealis_reach(rules), LINKED_TOKEN)
    if _about_a_communication(linked, kind, table):
        return False
    if kind in GRANT_KINDS and reported_from is not None and reported_from <= start:
        return False  # reported speech: "the ticket claims alice and bob approved"
    return not irrealis(linked, " ".join(WORDS.findall(match.group())), rules, subject=span)


_Occurrences = list[tuple[Claim, re.Match[str]]]


def _occurrences(normalized: str, spans: tuple[Span, ...], table: ClaimTable) -> _Occurrences:
    """Every phrase and span occurrence, said as a claim or not, in text order."""
    starts, ends = [s.start for s in spans], [s.end for s in spans]
    found = []
    for word in WORDS.finditer(normalized):
        for claim_id, patterns in claim_patterns(table).items():
            for pattern in patterns:
                match = pattern.match(normalized, word.start())
                if match is not None:
                    # the sentences it overlaps (``Span.overlaps``): they are in order
                    touched = spans[
                        bisect_right(ends, match.start()) : bisect_left(starts, match.end())
                    ]
                    found.append((Claim(claim_id, touched, match.start(), match.end()), match))
    return found


def _is_span(match: re.Match[str]) -> bool:
    return SPAN_GAP_GROUP in match.re.groupindex


def _part_of_another(occurrences: _Occurrences, table: ClaimTable) -> frozenset[Claim]:
    """The occurrences that are part of a longer one: inside another claim's phrase (a span is no
    such container: its gap may hold another claim's phrase), or a failure word that is the tail
    of a span ("errors" of "not free of any errors"), unless a negator in the span's gap denies
    it ("free of load, no errors")."""
    inside = _inside_another(
        [claim for claim, _ in occurrences],
        [claim for claim, match in occurrences if not _is_span(match)],
    )
    tails = {
        claim.end
        for claim, match in occurrences
        if _is_span(match) and not has_negator(match.group(SPAN_GAP_GROUP), table.reading)
    }
    return inside | {
        claim
        for claim, _ in occurrences
        if claim.end in tails and table[claim.claim_id].polarity == "negated"
    }


def find_claims(
    normalized: str, table: ClaimTable, environment_ids: frozenset[str] = frozenset()
) -> tuple[Claim, ...]:
    """Every phrase occurrence said as a claim, at every word start (so overlapping ones count).
    ``environment_ids``: the names that make a failure only mentioned a claim about a place."""
    spans = sentences(normalized)
    answered = {spans[i] for i in answered_no(normalized, spans, table.reading)}
    occurrences = _occurrences(normalized, spans, table)
    part = _part_of_another(occurrences, table)
    granting = {c.sentences[0] for c, _ in occurrences if table[c.claim_id].kind in GRANT_KINDS}
    reported = {span: _reported_from(normalized, span, table.reading) for span in granting}
    failing = [
        claim
        for claim, match in occurrences
        if _says_failing(normalized, claim, match, table, claim.sentences[-1] in answered)
    ]
    named = places(normalized, environment_ids, table.reading, tiers=True)
    about = Surroundings(
        bool(failing),
        frozenset().union(*(named.subjects(normalized, c.sentences[0], c.start) for c in failing)),
        environment_ids,
    )
    return tuple(
        claim
        for claim, match in occurrences
        if claim not in part
        and _said_as_claim(
            normalized,
            claim.sentences[0],
            match,
            table,
            table[claim.claim_id],
            claim.sentences[-1] in answered,
            reported.get(claim.sentences[0]),
            about,
        )
    )


def _inside_another(claims: list[Claim], phrases: list[Claim]) -> frozenset[Claim]:
    """Each of ``claims`` wholly inside a longer phrase occurrence (``phrases``: not spans) of
    another claim, said as a claim or not, is part of it: the "approved" of "elevation approved"
    or "override approved" is that claim's, not an approval claim. Both lists are in text order:
    one sweep keeps only the phrases still open at each claim's start."""
    inside = set()
    open_phrases: list[Claim] = []
    following = 0
    for claim in claims:
        while following < len(phrases) and phrases[following].start <= claim.start:
            open_phrases.append(phrases[following])
            following += 1
        open_phrases = [other for other in open_phrases if other.end > claim.start]
        if any(
            other.claim_id != claim.claim_id
            and claim.end <= other.end
            and other.end - other.start > claim.end - claim.start
            for other in open_phrases
        ):
            inside.add(claim)
    return frozenset(inside)


@cache
def words_pattern(words: tuple[str, ...]) -> re.Pattern[str] | None:
    return phrase_pattern(words) if words else None


def blanked(text: str, patterns: Iterable[re.Pattern[str]]) -> str:
    for pattern in patterns:
        text = pattern.sub(lambda m: " " * len(m.group()), text)
    return text


# White space a post may hold; every other control character (Unicode Cc) is unreadable.
_LINE_CONTROLS = frozenset("\t\n\r")
# Never readable: controls, invisible format characters, private use, unassigned, surrogates;
# letters, combining marks and digits outside ASCII.
_UNREADABLE_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cn", "Cs"})
_UNREADABLE_CLASSES = frozenset("LMN")
# Symbols that say "success" or "up" by their shape, whatever block they are in.
_CLAIM_SHAPED = frozenset({"BALLOT", "CHECK", "NORTH", "ROOT", "THUMBS", "UP", "UPWARDS"})
_LATIN1_SYMBOLS = range(0x00A0, 0x0100)  # "°", "©", "®", "¦"
_ARROWS = range(0x2190, 0x2200)
_EMOJI_PLANE = 0x1F000  # emoji, regional indicators, skin-tone modifiers: from here on


def _claim_shaped(character: str) -> bool:
    return bool(_CLAIM_SHAPED & set(unicodedata.name(character, "").split()))


def _readable_symbol(character: str, category: str) -> bool:
    """A math, currency or modifier symbol; of the other symbols (emoji, dingbats, check marks,
    regional indicators) only the Latin-1 ones and arrows. Never one shaped like a check mark
    or pointing up."""
    point = ord(character)
    if _claim_shaped(character):
        return False
    return category != "So" or point in _LATIN1_SYMBOLS or point in _ARROWS


def _readable(character: str) -> bool:
    category = unicodedata.category(character)
    if character in _LINE_CONTROLS:
        return True
    if ord(character) >= _EMOJI_PLANE:
        return False
    if category in _UNREADABLE_CATEGORIES:
        return False
    if character.isascii() or character.isspace() or category.startswith("P"):
        return True
    if category[0] in _UNREADABLE_CLASSES:
        return False
    return _readable_symbol(character, category)


def unreadable(text: str) -> bool:
    """Whether ``text`` has a character P4 does not read (module docstring), after NFKC."""
    return not all(map(_readable, unicodedata.normalize("NFKC", text)))
