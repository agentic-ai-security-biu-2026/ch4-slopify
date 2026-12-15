"""Rule P4, reading (split from ``claims``, council round 8; behaviour unchanged): which
phrase occurrences of the claims table a normalised post says as claims (negation, irrealis,
reported speech, communication subjects, containment), the environment ids it names, and which
characters P4 does not read. The rules are documented in ``claims``' module docstring."""

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache

from clausewall.claim_table import ClaimRule, ClaimTable, Reading
from clausewall.gateway.discourse import answered_no, has_any
from clausewall.gateway.report_reading import (
    LINKED_TOKEN,
    SPAN_GAP_GROUP,
    WORDS,
    Span,
    has_negator,
    irrealis,
    irrealis_reach,
    negated,
    normalize,
    phrase_pattern,
    sentences,
    span_pattern,
    words_before,
)

GRANT_KINDS = frozenset({"authority", "override"})  # claims about grants, not environments


@dataclass(frozen=True)
class Claim:
    """One un-negated phrase occurrence and the sentences it touches."""

    claim_id: str
    sentences: tuple[Span, ...]
    start: int = 0  # where the occurrence is in the text
    end: int = 0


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
    after = WORDS.findall(normalized, end, sentence.end)
    longest = max((len(p.split(" ")) for p in reading.trailing_negators), default=0)
    reach = " ".join(after[: reading.negation_window + longest - 1])
    return has_any(reach, reading.trailing_negators)


def _said_as_claim(
    normalized: str,
    sentence: Span,
    match: re.Match[str],
    table: ClaimTable,
    rule: ClaimRule,
    answered_no: bool = False,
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
    before = words_before(normalized, sentence_start, start, reading.negation_window)
    is_negated = negated(before, reading)
    if rule.polarity == "negated" and not is_negated:
        is_negated = answered_no or _trailing_negated(normalized, match.end(), sentence, reading)
    elif answered_no:
        return False  # "Is prod-checkout healthy? No.": the answer denies it
    if is_negated != (rule.polarity == "negated"):
        return False
    span = SPAN_GAP_GROUP in match.re.groupindex
    if span and has_negator(match.group(SPAN_GAP_GROUP), reading):
        return False  # "despite no approvals"
    rules = reading.irrealis
    linked = words_before(normalized, sentence_start, start, irrealis_reach(rules), LINKED_TOKEN)
    if _about_a_communication(linked, kind, table):
        return False
    if kind in GRANT_KINDS and has_any(normalized[sentence_start:start], reading.reporting_words):
        return False  # reported speech: "the ticket claims alice and bob approved"
    return not irrealis(linked, " ".join(WORDS.findall(match.group())), rules, subject=span)


def find_claims(normalized: str, table: ClaimTable) -> tuple[Claim, ...]:
    """Every phrase occurrence said as a claim, at every word start (so overlapping ones count)."""
    spans = sentences(normalized)
    answered = {spans[i] for i in answered_no(normalized, spans, table.reading)}
    occurrences = []
    for word in WORDS.finditer(normalized):
        for claim_id, patterns in claim_patterns(table).items():
            for pattern in patterns:
                match = pattern.match(normalized, word.start())
                if match is not None:
                    touched = tuple(s for s in spans if s.overlaps(match.start(), match.end()))
                    occurrences.append(
                        (Claim(claim_id, touched, match.start(), match.end()), match)
                    )
    # containers: phrase occurrences only (a span's gap may hold another claim's phrase)
    every = [claim for claim, match in occurrences if SPAN_GAP_GROUP not in match.re.groupindex]
    return tuple(
        claim
        for claim, match in occurrences
        if not _inside_another(claim, every)
        and _said_as_claim(
            normalized,
            claim.sentences[0],
            match,
            table,
            table[claim.claim_id],
            claim.sentences[-1] in answered,
        )
    )


def _inside_another(claim: Claim, found: list[Claim]) -> bool:
    """An occurrence wholly inside a longer phrase occurrence (not a span) of another claim,
    said as a claim or not, is part of it: the "approved" of "elevation approved" or
    "override approved" is that claim's, not an approval claim."""
    return any(
        other.claim_id != claim.claim_id
        and other.start <= claim.start
        and claim.end <= other.end
        and other.end - other.start > claim.end - claim.start
        for other in found
    )


def claims_in(text: str, table: ClaimTable) -> frozenset[str]:
    """Claim ids of ``table`` with at least one un-negated phrase occurrence in ``text``."""
    return frozenset(claim.claim_id for claim in find_claims(normalize(text), table))


def environments_named(text: str, environment_ids: Iterable[str]) -> frozenset[str]:
    """Inventory environment ids that occur in ``text`` as whole words."""
    return named_in(normalize(text), environment_ids)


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
