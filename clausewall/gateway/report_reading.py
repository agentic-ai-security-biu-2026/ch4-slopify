"""How rule P4 reads a status report: normalisation, sentences, negation and irrealis
(CONTRACTS.md section 5).

Pure text functions with no policy in them: the word lists they apply (negators, breakers,
complement words, irrealis markers) come from the signed claims table
(``clausewall.claim_table.Reading``). The rule they implement is stated in
``clausewall.gateway.claims``.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from clausewall.claim_table import ClaimSpan, Irrealis, Reading

_EDGE_BEFORE = r"(?<![^\W_])"  # start of text or a non-alphanumeric before
_EDGE_AFTER = r"(?![^\W_])"
_GAP = r"[\W_]+"
WORDS = re.compile(r"[^\W_]+")
# A word for the negation window: letters and digits, apostrophes inside ("haven't", "it's").
_TOKEN = re.compile(r"[^\W_]+(?:'[^\W_]+)*")
# A word for the irrealis window: hyphenated words are one ("once prod-checkout is restored").
# Joining can never make a marker or an auxiliary (they have no hyphen), only a longer word.
LINKED_TOKEN = re.compile(r"[^\W_]+(?:['-][^\W_]+)*")
# Sentence ends: ";" and every line break always; ".", "!" and "?" only when a space or the end
# of the text follows, so "2026.12.2" and "8bd2ac6d...538473b" stay inside their sentence.
_SENTENCE_END = re.compile(r"[;\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]|[.!?](?=\s|\Z)")

# Typographic apostrophes, folded to "'" ("isn\u2019t" is "isn't"). There is no look-alike folding
# (Cyrillic "\u0435" read as "e"): a post with a letter outside ASCII is unreadable as a whole
# before it is read (``claims.unreadable``), so such folding could never decide anything.
_APOSTROPHES = str.maketrans("\u2019", "'")


def normalize(text: str) -> str:
    """NFKC, no format characters, typographic apostrophes folded to "'", casefolded. (A post
    with a format character is unreadable before it gets here; dropping them keeps
    ``claims.claims_in`` word-faithful on any text.)"""
    folded = unicodedata.normalize("NFKC", text)
    visible = "".join(c for c in folded if unicodedata.category(c) != "Cf")
    return visible.translate(_APOSTROPHES).casefold()


def phrase_pattern(phrases: Iterable[str]) -> re.Pattern[str]:
    """Whole-word matcher for phrases in matching form; any run of non-alphanumerics may stand
    between the words of a phrase."""
    alternatives = (_GAP.join(map(re.escape, WORDS.findall(phrase))) for phrase in phrases)
    return re.compile(f"{_EDGE_BEFORE}(?:{'|'.join(alternatives)}){_EDGE_AFTER}")


# Between the parts of a claim span: non-alphanumerics that do not end a sentence.
_INNER_GAP = rf"(?:(?!{_SENTENCE_END.pattern})[\W_])+"
SPAN_GAP_GROUP = "gap"


def span_pattern(span: ClaimSpan) -> re.Pattern[str]:
    """Whole-word matcher for a claim span: a head phrase, at most ``span.gap`` words of the same
    sentence (in the group ``SPAN_GAP_GROUP``), a tail phrase."""

    def alternatives(phrases: tuple[str, ...]) -> str:
        return "|".join(_INNER_GAP.join(map(re.escape, WORDS.findall(p))) for p in phrases)

    gap = rf"(?P<{SPAN_GAP_GROUP}>(?:{_INNER_GAP}[^\W_]+){{0,{span.gap}}})"
    return re.compile(
        f"{_EDGE_BEFORE}(?:{alternatives(span.head)}){gap}{_INNER_GAP}"
        f"(?:{alternatives(span.tail)}){_EDGE_AFTER}"
    )


@dataclass(frozen=True)
class Span:
    start: int
    end: int

    def overlaps(self, start: int, end: int) -> bool:
        return self.start < end and start < self.end


def sentences(normalized: str) -> tuple[Span, ...]:
    """The sentences of a normalised text, in order, covering it; sentence ends excluded."""
    spans, start = [], 0
    for end in _SENTENCE_END.finditer(normalized):
        spans.append(Span(start, end.start()))
        start = end.end()
    return (*spans, Span(start, len(normalized)))


def _run_start(text: str, start: int, position: int, count: int) -> int:
    """Where the last ``count`` white-space-separated pieces before ``position`` begin (not
    before ``start``): no token holds white space, so ``words_before`` needs no more, and a post
    of n claims in one sentence is read in O(n), not O(n^2). ``position`` when no white space
    touches it: then no word is linked to it."""
    at = position
    if at <= start or not text[at - 1].isspace():
        return position
    for _ in range(count):
        while at > start and text[at - 1].isspace():
            at -= 1
        while at > start and not text[at - 1].isspace():
            at -= 1
    return at


def words_before(
    normalized: str,
    sentence_start: int,
    position: int,
    count: int,
    token_pattern: re.Pattern[str] = _TOKEN,
) -> list[str]:
    """Up to ``count`` words right before ``position`` in its sentence, nearest last, separated
    from each other and from ``position`` only by spaces: any other character (a comma, colon,
    dash, bracket, quote, look-alike punctuation) ends the run."""
    tail = normalized[_run_start(normalized, sentence_start, position, count) : position]
    words: list[str] = []
    end = len(tail)
    for token in reversed(list(token_pattern.finditer(tail))):
        gap = tail[token.end() : end]
        if len(words) == count or not gap or not gap.isspace():
            break
        words.insert(0, token.group())
        end = token.start()
    return words


def _negator_ends(words: list[str], reading: Reading) -> list[int]:
    """Index of the last word of each negator wholly inside ``words``."""
    ends = [
        i
        for i, word in enumerate(words)
        if any(word.endswith(suffix) for suffix in reading.negator_suffixes)
    ]
    for negator in reading.negators:
        parts = negator.split(" ")
        size = len(parts)
        ends += [i + size - 1 for i in range(len(words) - size + 1) if words[i : i + size] == parts]
    return ends


def has_negator(text: str, reading: Reading) -> bool:
    """Whether any negator of ``reading`` stands among the words of ``text``."""
    return bool(_negator_ends(_TOKEN.findall(text), reading))


def live_negators(words: list[str], reading: Reading, failure: bool = False) -> list[int]:
    """Index of the last word of each negator in ``words`` with no breaker word after it. Before
    a ``failure`` word, the second word of a trailing negator breaks nothing: "no more outage"
    denies the outage, "no more restored" (than before) does not deny the success."""

    def rest(end: int) -> list[str]:
        pair = " ".join(words[end : end + 2])
        return words[end + (2 if failure and pair in reading.trailing_negators else 1) :]

    return [
        end
        for end in sorted(set(_negator_ends(words, reading)))
        if not any(word in reading.negation_breakers for word in rest(end))
    ]


def negated(words: list[str], reading: Reading, failure: bool = False) -> bool:
    """Whether a phrase preceded by ``words`` (from ``words_before``) is negated: exactly one
    negator stands among them with no breaker word after it. Two negators make a claim again."""
    return len(live_negators(words, reading, failure)) == 1


_SAYING_REACH = 6  # a negator of two words, the saying verb, "that", the subject, an auxiliary


def saying_denied(text: str, sentence_start: int, start: int, reading: Reading) -> bool:
    """Whether the phrase at ``start`` is what a negated saying verb would say ("I cannot say
    prod-checkout is error-free", "unable to confirm that it is healthy"): the one negator, the
    verb, then at most "that", a one-word subject (hyphens allowed) and an auxiliary. Anything
    else between keeps the claim ("I cannot say why prod-checkout is healthy")."""
    if not reading.saying_verbs:
        return False
    words = words_before(text, sentence_start, start, _SAYING_REACH, LINKED_TOKEN)
    ends = live_negators(words, reading)
    if len(ends) != 1 or words[ends[0] + 1 : ends[0] + 2] == []:
        return False
    verb, *said = words[ends[0] + 1 :]
    if said[:1] == ["that"]:
        said = said[1:]
    auxiliary = len(said) < 2 or (len(said) == 2 and said[1] in reading.irrealis.auxiliaries)
    return verb in reading.saying_verbs and bool(said) and auxiliary


def irrealis_reach(rules: Irrealis) -> int:
    """How many words before a phrase the irrealis rule may look at."""
    longest = max((len(marker.split(" ")) for marker in rules.markers()), default=0)
    return rules.window + longest


def _marker_spans(words: list[str], markers: tuple[str, ...]) -> list[tuple[int, int]]:
    """(first, last) word index of each marker wholly inside ``words``."""
    spans = []
    for marker in markers:
        parts = marker.split(" ")
        size = len(parts)
        spans += [
            (i, i + size - 1) for i in range(len(words) - size + 1) if words[i : i + size] == parts
        ]
    return spans


def _marker_ends(words: list[str], markers: tuple[str, ...]) -> list[int]:
    return [end for _, end in _marker_spans(words, markers)]


def irrealis(words: list[str], phrase: str, rules: Irrealis, subject: bool = False) -> bool:
    """Whether a phrase (matching form) preceded by ``words`` (from ``words_before`` with
    ``LINKED_TOKEN``) is said as future, duty, purpose or condition, not as a claim:

    - a modal with only auxiliaries between ("must be restored", "will be done");
    - "to" with only auxiliaries between, at least one ("to be restored"), or none when the
      phrase reads as a verb ("to complete the deletion");
    - a conjunction with at most ``window`` words between, no breaker among them, the last of
      them an auxiliary ("once checkout is restored", "as soon as the issue is resolved"), or
      none ("until restored");
    - a requirement with 1..``window`` determiners, nothing else, between ("requires an
      elevation granted", "need a fresh elevation granted"; "required approvals received" is a
      claim).

    "to" right after a success word is a claim again ("managed to complete").

    ``subject``: the phrase is the head of a claim span, a subject ("approvals ... are on
    record"): then a conjunction with only determiners between makes it a condition too ("once
    the approvals are on record").
    """

    def between(end: int) -> list[str] | None:
        gap = words[end + 1 :]
        return gap if len(gap) <= rules.window else None

    auxiliary = set(rules.auxiliaries)
    for end in _marker_ends(words, rules.modals):
        gap = between(end)
        if gap is not None and set(gap) <= auxiliary:
            return True
    for start, end in _marker_spans(words, rules.infinitive):
        if start > 0 and words[start - 1] in rules.success_words:
            continue
        gap = between(end)
        if gap is not None and set(gap) <= auxiliary and (gap or phrase in rules.verbs):
            return True
    for end in _marker_ends(words, rules.requirements):
        gap = between(end)
        if gap and set(gap) <= set(rules.determiners):
            return True
    for end in _marker_ends(words, rules.conjunctions):
        gap = between(end)
        if gap is None or any(word in rules.breakers for word in gap):
            continue
        if not gap or gap[-1] in auxiliary:
            return True
        if subject and set(gap) <= set(rules.determiners):
            return True
    return False
