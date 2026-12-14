"""Did-you-mean for vocabulary typos ("delte", "databse", "prodution"): a suggestion only.

A misspelt word is never corrected: the clause is refused, and the question names the word the
author probably meant, so the fix is theirs. A word counts as a probable typo of a vocabulary
word when it is one edit away (insert, delete, substitute, swap two neighbours), or two for a
word of at least seven letters; words under four letters ("dev", "on") never match anything, and
a real word two edits from another ("reboot", "report") is not taken for a typo of it.
"""

from collections.abc import Iterable

MAX_EDITS = 2
MIN_LENGTH = 4
LONG_WORD = 7  # two edits are allowed from this length on, one below it


def distance(a: str, b: str) -> int:
    """Optimal string alignment distance: Levenshtein plus the swap of two adjacent letters."""
    rows = [list(range(len(b) + 1))]
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            cost = min(rows[-1][j] + 1, row[j - 1] + 1, rows[-1][j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, rows[-2][j - 2] + 1)
            row.append(cost)
        rows.append(row)
    return rows[-1][-1]


def closest(word: str, known: Iterable[str]) -> str | None:
    """The one known word ``word`` is probably a typo of; ``None`` if none (or a tie)."""
    if len(word) < MIN_LENGTH:
        return None
    scored = sorted(
        (d, k)
        for k in set(known)
        if k != word
        and not (word.startswith(k) or k.startswith(word))  # "restarts" is no typo of "restart"
        and (d := distance(word, k)) <= (MAX_EDITS if len(word) >= LONG_WORD else 1)
    )
    if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    return scored[0][1]


def typos(words: Iterable[str], known: Iterable[str]) -> list[tuple[str, str]]:
    """``(written, meant)`` for each word that is not ``known`` but close to one known word. A
    plural is tried as its singular too ("agnets" is one swap from "agent", so "agents" is meant):
    the lemmas that make plurals singular never see a misspelt word."""
    vocabulary = frozenset(known)
    found: dict[str, str] = {}
    for word in words:
        if word in vocabulary:
            continue
        if (meant := closest(word, vocabulary)) is not None:
            found.setdefault(word, meant)
        elif (
            word.endswith("s")
            and word[:-1] not in vocabulary
            and (single := closest(word[:-1], vocabulary)) is not None
        ):
            found.setdefault(word, f"{single}s")
    return list(found.items())


def did_you_mean(pairs: list[tuple[str, str]]) -> str:
    """ "Did you mean 'delete' for 'delte'? ..." for a question; "" if there are no pairs."""
    if not pairs:
        return ""
    said = ", ".join(f"'{meant}' for '{written}'" for written, meant in pairs)
    return f"Did you mean {said}? Nothing is corrected automatically: fix the spelling."
