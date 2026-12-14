r"""Rule P4's second reading of a post: the words a reader sees once markup and in-word
separators are gone (docs/CONTRACTS.md section 5, red-team finding on split claim words).

A claim word split by markup or by a separator that is not plain ASCII still reads as the word
to a person: "**Res**tored", "All g**oo**d", "R&#101;stored", "res<b></b>tored", "Rest\u200aored"
(hair space), "re\u00a0stored" (no-break space), "f\u2011ine" (non-breaking hyphen),
"r\u2e31estored", "gre\u2019en". The matcher reads whole words, so on the raw text each of
these was no claim at all. ``folded`` returns the text as such a reader sees it, and P4 reads
both: a claim found in either reading must be backed (``claims.unbacked_claims``). Folding only
ever joins pieces into a word or removes markup, so an honest post keeps every claim it had and
gains only the ones its markup spells.

The folding, in order:

1. HTML character references are decoded until none is left ("&amp;#101;" too).
2. Each inventory environment id written with any dash between its parts ("prod\u2011checkout")
   is replaced by its id with spaces around it, so step 3 never glues it to a neighbouring word
   and the post still names it.
3. A run of separators between two letters is removed: HTML tags and comments, the markdown
   markers ``*``, ``_``, ``~``, backtick and backslash, apostrophes (``'`` and typographic ones),
   and every character outside ASCII that is not a letter, mark or digit (spaces, dashes,
   dots, symbols). One exception keeps negation readable: an apostrophe right before a final
   "t" ("isn't", "can\u2019t") stays.
4. Every other HTML tag or comment becomes a space ("all <b>good</b>" reads "all good").

Not folded (residual R4): ASCII punctuation other than those markers ("re-stored", "re.stored",
"re/stored") and an ASCII space ("rest ored"): a person sees two pieces, not the word.
"""

import html
import re
import unicodedata
from collections.abc import Iterable
from functools import cache

_MAX_DECODE_ROUNDS = 8  # "&amp;" nesting deeper than this is left as it is (still read raw)
_TAG = re.compile(r"<!--.*?-->|</?[A-Za-z][^<>]{0,500}>", re.DOTALL)
_MARKERS = frozenset("*_~`\\")
_APOSTROPHES = frozenset("'\u2018\u2019\u02bc\u02b9\u2032\uff07")
_SEPARATOR_CLASSES = frozenset("ZPS")  # outside ASCII: spaces, punctuation, symbols
# Dashes an environment id may be written with: ASCII, Unicode dashes and hyphens, minus signs.
_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"


def _decoded(text: str) -> str:
    for _ in range(_MAX_DECODE_ROUNDS):
        decoded = html.unescape(text)
        if decoded == text:
            break
        text = decoded
    return text


@cache
def _environment_pattern(environment_ids: frozenset[str]) -> re.Pattern[str] | None:
    if not environment_ids:
        return None
    dash = f"[{re.escape(_DASHES)}]"
    alternatives = (
        dash.join(map(re.escape, env.split("-")))
        for env in sorted(environment_ids, key=lambda e: (-len(e), e))
    )
    return re.compile(f"(?<![A-Za-z0-9])(?:{'|'.join(alternatives)})(?![A-Za-z0-9])", re.IGNORECASE)


def _spaced_environments(text: str, environment_ids: frozenset[str]) -> str:
    pattern = _environment_pattern(environment_ids)
    if pattern is None:
        return text
    return pattern.sub(lambda m: f" {_DASHES[0].join(re.split(f'[{_DASHES}]', m.group()))} ", text)


def _separator(character: str) -> bool:
    if character in _MARKERS or character in _APOSTROPHES:
        return True
    return not character.isascii() and unicodedata.category(character)[0] in _SEPARATOR_CLASSES


def _units(text: str) -> list[tuple[str, bool]]:
    """``text`` cut into (piece, is a separator): an HTML tag or comment, else one character."""
    units: list[tuple[str, bool]] = []
    i = 0
    while i < len(text):
        tag = _TAG.match(text, i) if text[i] == "<" else None
        if tag is not None:
            units.append((tag.group(), True))
            i = tag.end()
        else:
            units.append((text[i], _separator(text[i])))
            i += 1
    return units


def _keeps_negation(run: list[str], rest: str) -> bool:
    """An apostrophe run right before a final "t": "isn't" stays "isn't"."""
    return (
        len(run) == 1
        and run[0] in _APOSTROPHES
        and rest[:1] in ("t", "T")
        and not rest[1:2].isalpha()
    )


def _joined(text: str) -> str:
    """``text`` with every separator run between two letters removed (step 3)."""
    units = _units(text)
    out: list[str] = []
    i = 0
    while i < len(units):
        piece, separator = units[i]
        if not separator:
            out.append(piece)
            i += 1
            continue
        end = i
        while end < len(units) and units[end][1]:
            end += 1
        run = [p for p, _ in units[i:end]]
        rest = "".join(p for p, _ in units[end : end + 2])
        before = out[-1][-1:] if out else ""
        between_letters = before.isalpha() and rest[:1].isalpha()
        if not between_letters or _keeps_negation(run, rest):
            out.extend(run)
        i = end
    return "".join(out)


def folded(text: str, environment_ids: Iterable[str]) -> str:
    """``text`` as a person reads it once markup and in-word separators are gone (module
    docstring)."""
    spaced = _spaced_environments(_decoded(text), frozenset(environment_ids))
    return _TAG.sub(" ", _joined(spaced))
