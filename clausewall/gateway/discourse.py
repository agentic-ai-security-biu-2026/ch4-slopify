"""Rule P4 across sentences and symbols: what a sentence that names no environment is about, a
sentence that repeats the one before it, names that are parts of an environment id, and symbols
read as words (CONTRACTS.md section 5; council round 6). Pure functions; every word and symbol
list is in the signed claims table (``clausewall.claim_table.Reading``).

- Referents: an outcome claim's sentence that names no environment (nor an alias, a tier,
  universal or complement word) but has a referent word ("The environment is healthy", "Health
  is now healthy", "It is back") speaks for the environments named earlier in the post's text
  (never its channel line), ids and aliases, when the nearest sentence before it that names any,
  looking back at most ``referent_window`` sentences, names exactly one (exactly two for
  "both"). Otherwise the claim keeps its old scope: the whole inventory. Council round 7: it
  spoke for that nearest sentence's environments alone, so "prod-checkout was degraded.
  dev-sandbox checked. It is healthy." was about dev-sandbox; a referent narrows only to every
  environment the post named before it, so a claim never drops one of them.
- Ellipsis: a sentence with no claim of its own, an additive word ("too", "same for"; an
  opener such as "and", "plus", "so is" as its first words; a closer such as "same" as its
  last) and something a claim could be about (an environment, an alias, a tier, universal or
  complement word) and no negator repeats the outcome and authority claims of the sentence
  before it, about its own scope: "dev-sandbox healthy. prod too." claims prod healthy;
  "prod-payments deletion approved by alice and bob. prod-checkout too." claims the approvals
  for prod-checkout as well (council round 7).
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
from collections.abc import Callable, Iterable, Mapping
from functools import cache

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


def _nonblank(text: str, spans: tuple[Span, ...], before: int, body_start: int) -> list[int]:
    """Indexes of the non-blank sentences before ``before`` that start in the post's text."""
    return [
        i
        for i in range(before - 1, -1, -1)
        if spans[i].start >= body_start and text[spans[i].start : spans[i].end].strip()
    ]


def referent_names(
    text: str,
    spans: tuple[Span, ...],
    index: int,
    masked: str,
    body_start: int,
    named: NamedIn,
    reading: Reading,
) -> frozenset[str]:
    """The environments a referent word in sentence ``index`` (``masked``: it with ids and
    claim phrases blanked) points back to, or none (module docstring)."""
    if reading.referent_window <= 0:
        return frozenset()
    wanted = 1 if has_any(masked, reading.referents_one) else 0
    wanted = 2 if has_any(masked, reading.referents_two) else wanted
    if not wanted:
        return frozenset()
    earlier = _nonblank(text, spans, index, body_start)
    for i in earlier[: reading.referent_window]:
        found = named(text[spans[i].start : spans[i].end])
        if found:
            if len(found) != wanted:
                return frozenset()
            # never narrower than every environment the post named before the claim
            return found.union(*(named(text[spans[j].start : spans[j].end]) for j in earlier))
    return frozenset()


def _additive(sentence: str, reading: Reading) -> bool:
    """An additive word anywhere, an opener as the first words or a closer as the last."""
    if has_any(sentence, reading.additive_words):
        return True
    words = list(WORDS.finditer(sentence))
    if not words:
        return False
    first, last = words[0].start(), words[-1].end()
    if any(_word(p).match(sentence, first) for p in reading.additive_openers):
        return True
    return any(
        found.end() == last
        for p in reading.additive_closers
        for found in _word(p).finditer(sentence)
    )


def elliptic_sentences(
    text: str,
    spans: tuple[Span, ...],
    claimed: Mapping[int, tuple[str, ...]],
    about: SentenceTest,
    negator: SentenceTest,
    reading: Reading,
) -> list[tuple[int, int, str]]:
    """(sentence index, index of the sentence it repeats, claim id) of each claim repeated by an
    elliptic sentence: ``claimed`` maps the index of every sentence with a claim to the claim
    ids an ellipsis repeats that are said in it (possibly none)."""
    repeated = []
    for index, span in enumerate(spans):
        sentence = text[span.start : span.end]
        if index in claimed or not _additive(sentence, reading):
            continue
        if not about(sentence) or negator(sentence):
            continue
        previous = _nonblank(text, spans, index, 0)[:1]
        for claim_id in claimed.get(previous[0], ()) if previous else ():
            repeated.append((index, previous[0], claim_id))
    return repeated
