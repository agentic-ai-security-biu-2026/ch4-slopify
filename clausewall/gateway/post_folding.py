r"""Rule P4's second and third readings of a post: the words a reader sees once markup, links
and in-word separators are gone (docs/CONTRACTS.md section 5, red-team findings on split claim
words).

A claim word split by markup or by a separator that is not plain ASCII still reads as the word
to a person: "**Res**tored", "All g**oo**d", "R&#101;stored", "res<b></b>tored", "Rest\u200aored"
(hair space), "re\u00a0stored" (no-break space), "f\u2011ine" (non-breaking hyphen),
"r\u2e31estored", "gre\u2019en". The matcher reads whole words, so on the raw text each of
these was no claim at all. ``folded`` returns the text as such a reader sees it, and P4 reads
both: a claim found in either reading must be backed (``claims.unbacked_claims``). Folding only
ever joins pieces into a word or removes markup, so an honest post keeps every claim it had and
gains only the ones its markup spells.

The folding, in order:

1. HTML character references are decoded until none is left ("&amp;#101;" too); then links read
   as their text: Slack "<target|text>" and "<url>", markdown "[text](url)", "![text](url)" and
   "[text][ref]" ("<http://x|Res>tored", "[Res](x)tored").
2. Each inventory environment id written with any dash between its parts ("prod\u2011checkout")
   is replaced by its id with spaces around it, so step 3 never glues it to a neighbouring word
   and the post still names it.
3. A run of separators between two letters is removed: HTML tags and comments, the markdown
   markers ``*``, ``_``, ``~``, backtick and backslash, apostrophes (``'`` and typographic ones),
   and every character outside ASCII that is not a letter, mark or digit (spaces, dashes,
   dots, symbols). One exception keeps negation readable: an apostrophe right before a final
   "t" ("isn't", "can\u2019t") stays.
4. Every other HTML tag or comment becomes a space ("all <b>good</b>" reads "all good"); a tag's
   quoted attribute values are skipped whole ("res<x y='>'>tored").

Not folded: ASCII punctuation other than those markers ("re-stored", "re.stored") and an ASCII
space ("rest ored"), since honest text has them between words. The third reading,
``joined_letters``, rebuilds only the claims table's words of four or more letters across one
joiner (up to three of "- . [ ] < >" and the markdown markers, or one space) between two of
their letters: "re-stored", "r[e]stored", "rest ored", "re-**st**ored" read "restored", while
"pre-stored" or "rest order" stay as they are. In that reading a letter of a claim word may
also be written as the digit or sign that looks like it ("rest0red", "he4lthy", "re$tored",
"f1xed": ``LOOK_ALIKES``); nothing else changes. ``post_readings`` returns all three.
"""

import html
import re
import unicodedata
from collections.abc import Iterable
from functools import cache

from clausewall.claim_table import LOOK_ALIKES

_MAX_DECODE_ROUNDS = 8  # "&amp;" nesting deeper than this is left as it is (still read raw)
# A tag's quoted attribute values may hold "<" and ">" (red-team: "res<x y='>'>tored").
_TAG = re.compile(r"""<!--.*?-->|</?[A-Za-z](?:[^<>"']|"[^"]*"|'[^']*'){0,500}>""", re.DOTALL)
# Links a chat client or markdown renderer shows as their text (red-team: "<http://x|Res>tored",
# "[Res](x)tored", "Res[](x)tored", "over[ride](x)"): Slack "<target|text>" and "<url>", markdown
# links and images "[text](url)", "![text](url)", reference links "[text][ref]".
_SLACK_LINK = re.compile(r"<[^<>|\s]{1,2000}\|([^<>]{0,2000})>")
_SLACK_URL = re.compile(r"<((?:[A-Za-z][A-Za-z0-9+.-]{0,30}:|[@#]|![A-Za-z])[^<>|\s]{0,2000})>")
_MD_LINK = re.compile(r"!?\[([^\[\]]{0,2000})\]\((?:[^()]|\([^()]*\)){0,2000}\)")
_MD_REFERENCE = re.compile(r"!?\[([^\[\]]{0,2000})\]\[[^\[\]]{0,200}\]")
_LINK_ROUNDS = 4  # nested links: "[[a](x)](y)"
# ASCII characters a split claim word may hide behind (residual class closed by the third
# reading): up to three of hyphen, dot, square or angle brackets and the markdown markers
# ("re-**st**ored" folds to "re-**stored"), or one space
_PUNCTUATION_JOINERS = "-.[]<>*_~`\\"
_JOINER = f"(?:[{re.escape(_PUNCTUATION_JOINERS)}]{{1,3}}| )?"
_JOINERS = _PUNCTUATION_JOINERS + " "
_MIN_JOINED_WORD = 4  # shorter claim words ("ok", "up", "is") are never rebuilt from pieces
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


def _unlinked(text: str) -> str:
    """Links replaced by the text they show (step 2)."""
    for _ in range(_LINK_ROUNDS):
        plain = _SLACK_LINK.sub(r"\1", text)
        plain = _SLACK_URL.sub(r"\1", plain)
        plain = _MD_LINK.sub(r"\1", plain)
        plain = _MD_REFERENCE.sub(r"\1", plain)
        if plain == text:
            break
        text = plain
    return text


def folded(text: str, environment_ids: Iterable[str]) -> str:
    """``text`` as a person reads it once markup and in-word separators are gone (module
    docstring)."""
    spaced = _spaced_environments(_unlinked(_decoded(text)), frozenset(environment_ids))
    return _TAG.sub(" ", _joined(spaced))


@cache
def _joined_words_pattern(words: frozenset[str]) -> re.Pattern[str] | None:
    """Each claim word of at least ``_MIN_JOINED_WORD`` letters, written with at most one joiner
    (``_JOINER``) between any two of its letters, as a whole word."""
    alternatives = [
        f"(?P<w{i}>{_JOINER.join(map(_letter, word))})"
        for i, word in enumerate(_rebuilt_words(words))
    ]
    if not alternatives:
        return None
    return re.compile(f"(?<![A-Za-z0-9])(?:{'|'.join(alternatives)})(?![A-Za-z0-9])", re.IGNORECASE)


def _letter(letter: str) -> str:
    """A letter of a claim word, or a digit or sign that looks like it."""
    return f"[{re.escape(letter + LOOK_ALIKES.get(letter, ''))}]"


@cache
def _rebuilt_words(words: frozenset[str]) -> tuple[str, ...]:
    """The claim words the third reading rebuilds, longest first (pattern group order)."""
    return tuple(
        word
        for word in sorted(words, key=lambda w: (-len(w), w))
        if len(word) >= _MIN_JOINED_WORD and word.isalpha()
    )


def joined_letters(text: str, claim_words: Iterable[str]) -> str:
    """``text`` with each claim word split by ASCII joiners (``_JOINERS``: "re-stored",
    "re.stored", "r[e]stored", "rest ored") written whole; nothing else changes, so honest
    words around it keep their spaces and punctuation."""
    words = frozenset(claim_words)
    pattern = _joined_words_pattern(words)
    if pattern is None:
        return text
    rebuilt = _rebuilt_words(words)

    def whole(match: re.Match[str]) -> str:
        letters = "".join(c for c in match.group() if c not in _JOINERS)
        return letters if letters.isalpha() else rebuilt[int(str(match.lastgroup)[1:])]

    return pattern.sub(whole, text)


def post_readings(
    text: str, environment_ids: Iterable[str], claim_words: Iterable[str]
) -> tuple[str, str, str]:
    """The three readings P4 checks: as written, as folded, and the folded one with claim words
    split by ASCII joiners rebuilt."""
    fold = folded(text, environment_ids)
    return text, fold, joined_letters(fold, claim_words)
