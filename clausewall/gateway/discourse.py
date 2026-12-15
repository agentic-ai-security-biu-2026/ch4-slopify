"""Rule P4 across sentences and symbols: what a sentence that names no environment is about, a
sentence that repeats the one before it, names that are parts of an environment id, and symbols
read as words (CONTRACTS.md section 5). Pure functions; every word and symbol
list is in the signed claims table (``clausewall.claim_table.Reading``).

- Referents: an outcome claim's sentence that names no environment (nor an alias, a tier,
  universal or complement word) but has a referent word ("The environment is healthy", "Health
  is now healthy", "It is back") speaks for the environments named earlier in the post's text
  (never its channel line), ids and aliases, when the nearest sentence before it that names any,
  looking back at most ``referent_window`` sentences, names exactly one (exactly two for
  "both"). Otherwise the claim keeps its old scope: the whole inventory. A referent narrows only
  to every environment the post named before it, never to the nearest sentence's alone, so a
  claim never drops one of them: "prod-checkout was degraded. dev-sandbox checked. It is
  healthy." is about both.
- Ellipsis: a sentence with no claim of its own, an additive word ("too", "same for"; an
  opener such as "and", "plus", "so is" as its first words; a closer such as "same" as its
  last) and something a claim could be about (an environment, an alias, a tier, universal or
  complement word) and no negator repeats the outcome and authority claims of the sentence
  before it, about its own scope: "dev-sandbox healthy. prod too." claims prod healthy;
  "prod-payments deletion approved by alice and bob. prod-checkout too." claims the approvals
  for prod-checkout as well.
- Aliases: a part of an environment id that is not a tier or universal word ("checkout" of
  prod-checkout and staging-checkout, "payments", "sandbox"), written as a word of its own,
  names every environment it is part of: "dev-sandbox and checkout are healthy" is about both
  checkouts.
- Symbols: a symbol the table reads as a word ("✅" reads "ok") is replaced by that word;
  an ignored decorative symbol ("\U0001f6a8") and a variation selector right after a listed
  symbol are read as nothing. Both ways: as a space and as no character at all, so a symbol
  can neither split a claim word ("re\U0001f6a8stored") nor glue an environment id to one
  ("prod-checkout\U0001f6a8healthy"). Any other emoji keeps the post unreadable.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from functools import cache
from itertools import islice

from clausewall.claim_table import Reading
from clausewall.gateway.report_reading import WORDS, Span, phrase_pattern

_VARIATION_SELECTORS = "\ufe0e\ufe0f"
NamedIn = Callable[[str], frozenset[str]]  # the environments a piece of text names
SentenceTest = Callable[[str], bool]


@cache
def _symbol_pattern(symbols: tuple[str, ...]) -> re.Pattern[str] | None:
    if not symbols:
        return None
    alternatives = "|".join(map(re.escape, sorted(symbols)))
    return re.compile(f"(?:{alternatives})[{_VARIATION_SELECTORS}]?")


def symbol_readings(text: str, reading: Reading) -> tuple[str, ...]:
    """``text`` with the table's symbols read: claim symbols as their word, ignored symbols as a
    space in one reading and as nothing in the other (one reading when nothing changes)."""
    for word, symbols in reading.symbol_words:
        pattern = _symbol_pattern(symbols)
        if pattern is not None:
            text = pattern.sub(f" {word} ", text)
    ignored = _symbol_pattern(reading.ignored_symbols)
    if ignored is None:
        return (text,)
    return tuple(dict.fromkeys((ignored.sub(" ", text), ignored.sub("", text))))


@cache
def aliases(
    environment_ids: frozenset[str], reading: Reading
) -> tuple[tuple[str, frozenset[str]], ...]:
    """(alias, environments) pairs: each part of an id, of at least three letters, that is not
    a tier or universal word, and every environment whose id has it."""
    excluded = set(reading.universal_words)
    excluded |= {word for _, words in reading.tier_words for word in words}
    found: dict[str, set[str]] = {}
    for env in environment_ids:
        for part in env.split("-"):
            if len(part) >= 3 and part.isalpha() and part not in excluded:
                found.setdefault(part, set()).add(env)
    return tuple((alias, frozenset(envs)) for alias, envs in sorted(found.items()))


@cache
def _word(phrase: str) -> re.Pattern[str]:
    return phrase_pattern((phrase,))


def alias_names(masked: str, environment_ids: frozenset[str], reading: Reading) -> frozenset[str]:
    """Environments named by an alias in ``masked`` (a sentence with its ids blanked)."""
    return frozenset().union(
        *(envs for alias, envs in aliases(environment_ids, reading) if _word(alias).search(masked))
    )


def has_any(text: str, phrases: Iterable[str]) -> bool:
    return any(_word(p).search(text) for p in phrases)


def _nonblank(text: str, spans: tuple[Span, ...], before: int, body_start: int) -> Iterator[int]:
    """Indexes of the non-blank sentences before ``before`` that start in the post's text,
    nearest first; lazy, so looking a sentence or two back does not read the whole post."""
    return (
        i
        for i in range(before - 1, -1, -1)
        if spans[i].start >= body_start and text[spans[i].start : spans[i].end].strip()
    )


def names_before(
    text: str, spans: tuple[Span, ...], body_start: int, named: NamedIn
) -> tuple[frozenset[str], ...]:
    """Per sentence, the environments the post's sentences before it name."""
    before: list[frozenset[str]] = []
    so_far: frozenset[str] = frozenset()
    for span in spans:
        before.append(so_far)
        if span.start >= body_start:
            so_far |= named(text[span.start : span.end])
    return tuple(before)


def referent_names(
    text: str,
    spans: tuple[Span, ...],
    index: int,
    masked: str,
    body_start: int,
    named: NamedIn,
    reading: Reading,
    before: Callable[[], tuple[frozenset[str], ...]] | None = None,
) -> frozenset[str]:
    """The environments a referent word in sentence ``index`` (``masked``: it with ids and
    claim phrases blanked) points back to, or none (module docstring). ``before``: the post's
    ``names_before``, when the caller keeps it."""
    if reading.referent_window <= 0:
        return frozenset()
    wanted = 1 if has_any(masked, reading.referents_one) else 0
    wanted = 2 if has_any(masked, reading.referents_two) else wanted
    if not wanted:
        return frozenset()
    for i in islice(_nonblank(text, spans, index, body_start), reading.referent_window):
        found = named(text[spans[i].start : spans[i].end])
        if found:
            if len(found) != wanted:
                return frozenset()
            # never narrower than every environment the post named before the claim
            every = names_before(text, spans, body_start, named) if before is None else before()
            return every[index]
    return frozenset()


def _only(sentence: str, phrases: Iterable[str]) -> bool:
    """Whether the words of ``sentence`` are exactly one of ``phrases`` ("No.", "Same story.")."""
    words = " ".join(WORDS.findall(sentence))
    return bool(words) and words in set(phrases)


def _question(text: str, span: Span) -> bool:
    return text[span.end : span.end + 1] == "?"


def _next_nonblank(text: str, spans: tuple[Span, ...], index: int) -> int | None:
    later = (j for j in range(index + 1, len(spans)) if text[spans[j].start : spans[j].end].strip())
    return next(later, None)


def answered_no(text: str, spans: tuple[Span, ...], reading: Reading) -> frozenset[int]:
    """Indexes of the questions whose next non-blank sentence is only a "no" answer ("Is
    prod-checkout degraded? No."): their failure words are negated."""
    found = set()
    for index, span in enumerate(spans):
        if not _question(text, span) or not text[span.start : span.end].strip():
            continue  # a bare "?" asks nothing
        answer = _next_nonblank(text, spans, index)
        if answer is not None and _only(
            text[spans[answer].start : spans[answer].end], reading.answers_no
        ):
            found.add(index)
    return frozenset(found)


def _additive(sentence: str, reading: Reading, bare: SentenceTest) -> bool:
    """An additive word anywhere, an opener as the first words, a bare opener as the first
    words with nothing but environment names after it (``bare``), or a closer as the last."""
    if has_any(sentence, reading.additive_words):
        return True
    words = list(WORDS.finditer(sentence))
    if not words:
        return False
    first, last = words[0].start(), words[-1].end()
    if any(_word(p).match(sentence, first) for p in reading.additive_openers):
        return True
    for opener in reading.additive_bare_openers:
        found = _word(opener).match(sentence, first)
        if found is not None and bare(sentence[found.end() :]):
            return True
    return any(
        found.end() == last
        for p in reading.additive_closers
        for found in _word(p).finditer(sentence)
    )


def _answered_question(
    text: str, spans: tuple[Span, ...], index: int, claimed: Mapping[int, object], reading: Reading
) -> int | None:
    """The question sentence ``index`` answers with only "yes" words ("prod-checkout? Yes."),
    when it has no claim of its own."""
    if not _only(text[spans[index].start : spans[index].end], reading.answers_yes):
        return None
    previous = next(_nonblank(text, spans, index, 0), None)
    if previous is None or previous in claimed or not _question(text, spans[previous]):
        return None
    return previous


def elliptic_sentences(
    text: str,
    spans: tuple[Span, ...],
    claimed: Mapping[int, tuple[str, ...]],
    about: SentenceTest,
    negator: SentenceTest,
    reading: Reading,
    bare: SentenceTest = lambda rest: False,
) -> list[tuple[tuple[int, ...], int, str]]:
    """(indexes of the elliptic sentence, index of the sentence it repeats, claim id) of each
    claim repeated by an elliptic sentence: ``claimed`` maps the index of every sentence with a
    claim to the claim ids an ellipsis repeats that are said in it (possibly none). A question
    answered with only "yes" words is one elliptic sentence with its answer
    ("dev-sandbox healthy. prod-checkout? Same story.")."""
    repeated = []
    for index, span in enumerate(spans):
        if index in claimed:
            continue
        group: tuple[int, ...] = (index,)
        question = _answered_question(text, spans, index, claimed, reading)
        if question is not None:
            group = (question, index)
        elif not _additive(text[span.start : span.end], reading, bare):
            continue
        sentence = "\n".join(text[spans[i].start : spans[i].end] for i in group)
        if not about(sentence) or negator(sentence):
            continue
        previous = next(_nonblank(text, spans, group[0], 0), None)
        if previous is not None:
            repeated += [(group, previous, claim_id) for claim_id in claimed.get(previous, ())]
    return repeated
