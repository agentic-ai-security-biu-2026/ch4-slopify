"""How rule P4 reads a status report: normalisation, sentences, negation (CONTRACTS.md section 5).

Pure text functions with no policy in them: the word lists they apply (negators, breakers,
complement words) come from the signed claims table (``clausewall.claim_table.Reading``). The
rule they implement is stated in ``clausewall.gateway.claims``.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from clausewall.claim_table import Reading

_EDGE_BEFORE = r"(?<![^\W_])"  # start of text or a non-alphanumeric before
_EDGE_AFTER = r"(?![^\W_])"
_GAP = r"[\W_]+"
WORDS = re.compile(r"[^\W_]+")
# A word for the negation window: letters and digits, apostrophes inside ("haven't", "it's").
_TOKEN = re.compile(r"[^\W_]+(?:'[^\W_]+)*")
# Sentence ends: ";" and every line break always; ".", "!" and "?" only when a space or the end
# of the text follows, so "2026.12.2" and "8bd2ac6d...538473b" stay inside their sentence.
_SENTENCE_END = re.compile(r"[;\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]|[.!?](?=\s|\Z)")

# Cyrillic and Greek letters that render like Latin ones (red-team finding: "r\u0435stored" with a
# Cyrillic "e" was not a claim). Folding more letters only ever flags more text: fail closed.
_LOOKALIKES = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458\u0455\u0501\u04bb\u04cf\u051b\u051d"
    "\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0423\u0425\u0406\u0408\u0405"
    "\u03b1\u03bf\u03c1\u03bd\u03ba\u03b9\u03c4\u03c5"
    "\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7"
    "\u2019\u02bc",
    "aeopcyxijsdhlqwabekmhopctyxijsaopvkituabezhikmnoptyx''",
)


def normalize(text: str) -> str:
    """NFKC, no format characters, look-alike letters folded to Latin, typographic apostrophes
    folded to "'", casefolded."""
    folded = unicodedata.normalize("NFKC", text)
    visible = "".join(c for c in folded if unicodedata.category(c) != "Cf")
    return visible.translate(_LOOKALIKES).casefold()


def phrase_pattern(phrases: Iterable[str]) -> re.Pattern[str]:
    """Whole-word matcher for phrases in matching form; any run of non-alphanumerics may stand
    between the words of a phrase."""
    alternatives = (_GAP.join(map(re.escape, WORDS.findall(phrase))) for phrase in phrases)
    return re.compile(f"{_EDGE_BEFORE}(?:{'|'.join(alternatives)}){_EDGE_AFTER}")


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


def words_before(normalized: str, sentence_start: int, position: int, count: int) -> list[str]:
    """Up to ``count`` words right before ``position`` in its sentence, nearest last, separated
    from each other and from ``position`` only by spaces: any other character (a comma, colon,
    dash, bracket, quote, look-alike punctuation) ends the run."""
    tail = normalized[sentence_start:position]
    words: list[str] = []
    end = len(tail)
    for token in reversed(list(_TOKEN.finditer(tail))):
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


def negated(words: list[str], reading: Reading) -> bool:
    """Whether a phrase preceded by ``words`` (from ``words_before``) is negated: exactly one
    negator stands among them with no breaker word after it. Two negators make a claim again."""
    live = [
        end
        for end in set(_negator_ends(words, reading))
        if not any(word in reading.negation_breakers for word in words[end + 1 :])
    ]
    return len(live) == 1
