"""The symbols of a clause: every one the grammar does not read is named and refused.

The tokenizer reads words and commas, so any other character would vanish: ">1 engineer" would
read as one engineer, "!production" as production. Only punctuation that changes nothing, or that
the grammar does read, passes: a comma between words, the stop that ends a sentence, an
apostrophe in a word ("can't", "engineers'"), "-" and "_" inside a word, ":" in a time of day
("22:00"), and Markdown emphasis and code marks around words ("**production**", "`db_write`").
Letters and digits that are not ASCII are asked about in ``patterns``.
"""

import re
import unicodedata

# a pair of emphasis or code marks around whole words: taken off, the words inside are read
_MARKED = re.compile(r"(?<![\w*`])(?P<mark>\*{1,3}|_{1,3}|`{1,3})(?=\S)(?P<text>.+?)(?<=\S)"
                     r"(?P=mark)(?![\w*`])")  # fmt: skip
_READ = re.compile(
    r"\s"
    r"|(?<=[^\d]),|,(?!\d)"  # not "1,5" or "1,000"
    r"|\.(?=[\s\")\]]|$)(?<!\.\.)"
    r"|(?<=[A-Za-z0-9])['\u2019](?=[A-Za-z])|(?<=[A-Za-z]s)['\u2019](?=\s|$)"
    r"|(?<=[A-Za-z0-9])[-_](?=[A-Za-z0-9])"
    r"|(?<=\d):(?=\d)"
)

_NUMBER = "Write the exact number, e.g. 'two different engineers' or 'within the last 30 minutes'."
_NAMES = "Name what is meant, e.g. the tiers the rule covers: 'on production or staging'."
_JOIN = "Join two names with 'or' (either one is covered)."
_STOP = "End the sentence with one full stop."
_NOTE = "Work the words into the sentence, or move a note out of the bullet."
_HINTS = (  # (the symbols, what to write instead); at most two that apply are given
    (
        "<>=\u2264\u2265\u2266\u2267\u226e\u226f\u2270\u2271\uff1c\uff1e\uff1d\u00b1+%~\u2248#",
        _NUMBER,
    ),
    ("!\u2260\u00ac\uffe2^\u2209\u2717\u2718\u274c*?$", _NAMES),
    ("/\uff0f\u2215\u2044&\uff06|\\", _JOIN),
    ("()[]{};:\u2014\u2013\u2026", _NOTE),
    ("\"'\u2018\u2019\u201c\u201d`", "Write the words without quotation marks."),
    ("-\u2010\u2011\u2212", "Write '-' only inside a word; say a minus or an exclusion in words."),
    (".", f"Write a whole number. {_STOP}"),
)
_NEGATED = re.compile(r"[!<]=|<>|~(?=\s*[A-Za-z])|=")  # "!=", "<>", "~production": names, not sums


def unmarked(text: str) -> str:
    """``text`` without its paired Markdown emphasis and code marks."""
    while (plain := _MARKED.sub(r"\g<text>", text)) != text:
        text = plain
    return text


def unread_symbols(text: str) -> tuple[str, ...]:
    """Each run of symbols in ``text`` that the grammar does not read, once, as written."""
    plain = unmarked(text)
    runs: list[str] = []
    end = -1
    for index, char in enumerate(plain):
        if char.isalnum() or _READ.match(plain, index):
            continue
        together = index == end and char not in "()[]{}\"'"
        runs = [*runs[:-1], runs[-1] + char] if together and runs else [*runs, char]
        end = index + 1
    return tuple(dict.fromkeys(runs))


def _shown(symbol: str) -> str:
    if symbol.isprintable() and not unicodedata.combining(symbol[0]):
        return f"'{symbol}'"
    return f"the hidden character {unicodedata.name(symbol[0], f'U+{ord(symbol[0]):04X}')}"


def _hint(text: str, symbols: tuple[str, ...]) -> str:
    said = "".join(symbols)
    if set(said) <= {"?", "!"} and text.rstrip().endswith(symbols[-1]):
        return _STOP
    if _NEGATED.search(text) and not re.search(r"[<>=~]\s*\d", text):
        return _NAMES
    hints = [hint for chars, hint in _HINTS if set(chars) & set(said)]
    return " ".join(hints[:2]) or _NOTE


def symbol_question(text: str) -> str | None:
    """Why ``text`` is refused for the symbols in it; ``None`` if the grammar reads them all."""
    symbols = unread_symbols(text)
    if not symbols:
        return None
    one = len(symbols) == 1
    return (
        f"The grammar reads words, not symbols, so {', '.join(_shown(s) for s in symbols)} "
        f"{'is' if one else 'are'} not read, and never skipped: it could change the rule. Say "
        f"what {'it means' if one else 'they mean'} in words. {_hint(text, symbols)}"
    )
