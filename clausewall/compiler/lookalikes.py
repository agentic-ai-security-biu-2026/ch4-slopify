"""Rule ids written with letters that only look like ASCII ones ("P2" with a Cyrillic letter).

A rule's id is plain ASCII. A bold head or a reference that shows as "P2" but is spelt with
another letter names no rule to the compiler and names P2 to a reader, so it stops the build.
Two things are such an id, and nothing else is: prose in any script is left alone.

- a *head*, a bold word before a dash or a colon, that holds a digit and reads as ASCII once its
  look-alikes are replaced, or that mixes ASCII letters with letters of another script;
- a *reference*: a word that reads as an id of this runbook once its look-alikes, full-width
  forms, other digits and accents are put in ASCII. An id without a digit ("HA") may be a word of
  another script (Russian has one drawn so), so it counts only in bold or if the word mixes the two.
"""

import re
import unicodedata

# letters of other scripts drawn as an ASCII one (after NFKD, which covers full-width, bold and
# other compatibility forms). Upper case first, then lower.
_PAIRS = (
    (
        "\u0410\u0412\u0415\u0405\u0406\u0408\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0423\u0425\u04ae\u050c\u051a\u051c\u04ba\u04c0",
        "ABESIJKMHOPCTYXYGQWhI",
    ),  # Cyrillic
    (
        "\u0430\u0435\u0455\u0456\u0458\u043a\u043e\u0440\u0441\u0443\u0445\u04af\u0501\u051b\u051d\u04bb\u04cf",
        "aesijkopcyxydqwhl",
    ),
    (
        "\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7\u03f9\u03fa",
        "ABEZHIKMNOPTYXCM",
    ),  # Greek
    ("\u03b1\u03bd\u03b9\u03ba\u03bf\u03c1\u03c5\u03c7\u03f2\u03b3", "avikopuxcy"),
    ("\u054d\u054f\u0555\u053c\u0570\u0578\u057d\u0585\u0581", "USOLhnuog"),  # Armenian
    (
        "\u13aa\u13f4\u13df\u13a0\u13ac\u13bb\u13ab\u13e6\u13de\u13b7\u13e2\u13d2\u13da\u13a2\u13d9\u13b3\u13c3",
        "ABCDEHJKLMPRSTVWZ",
    ),  # Cherokee
    (
        "\ua4ee\ua4d0\ua4da\ua4d3\ua4f0\ua4dd\ua4d6\ua4e7\ua4f2\ua4d9\ua4d7\ua4e1\ua4df\ua4e0\ua4f3\ua4d1\ua4e3\ua4e2\ua4d4\ua4f4\ua4e6\ua4ea\ua4eb\ua4ec\ua4dc",
        "ABCDEFGHIJKLMNOPRSTUVWXYZ",
    ),  # Lisu
    ("\u0131\u0237\u0251\u0261\u0269", "ijagi"),  # Latin letters of their own
)
_LOOKS = {
    other: plain for others, plains in _PAIRS for other, plain in zip(others, plains, strict=True)
}

_WORD = r"[\w\u0300-\u036f-]+"
_HEAD = re.compile(
    rf"(?:\*\*|__)(?P<id>(?!_){_WORD}?)(?:\*\*|__)\s*(?:(?P<dash>[\u2010-\u2015\u2212])|[:\uff1a-])"
)
_BOLD = re.compile(rf"(?:\*\*|__)(?P<id>(?!_){_WORD}?)(?:\*\*|__)")
_TOKEN = re.compile(_WORD)


def in_ascii(word: str) -> str:
    """``word`` with each look-alike as the ASCII character it is drawn as, where it has one."""
    out = []
    for char in unicodedata.normalize("NFKD", word):
        if char.isascii():
            out.append(char)
        elif not unicodedata.combining(char):
            digit = unicodedata.digit(char, None)
            out.append(_LOOKS.get(char, char) if digit is None else str(digit))
    return "".join(out)


def _named(word: str) -> str:
    """The characters of ``word`` outside ASCII, by code point and name."""
    others = dict.fromkeys(c for c in word if not c.isascii())
    return ", ".join(f"'{c}' (U+{ord(c):04X} {unicodedata.name(c, 'unnamed')})" for c in others)


def _mixes(word: str) -> bool:
    """ASCII letters beside letters drawn as ASCII ones (not "Café": an accent is no look-alike)."""
    alike = any(not c.isascii() and in_ascii(c).isascii() and c in _LOOKS for c in word)
    return alike and any(c.isascii() and c.isalpha() for c in word)


def _message(word: str, shown: str) -> str:
    return (
        f"the rule id '{word}' is not plain ASCII: it holds {_named(word)}. A reader sees "
        f"'{shown}', the compiler sees another word, so it would name no rule. Type the id in "
        "plain ASCII letters and digits"
    )


def lookalike_head(raw: str) -> str | None:
    """Why ``raw`` has a bold rule id that only looks like one, or ``None``."""
    for match in _HEAD.finditer(raw):
        word = match["id"]
        if word.isascii():
            continue
        plain = in_ascii(word)
        has_digit = re.search(r"[0-9]", plain) is not None
        if (has_digit and (plain.isascii() or re.search(r"[A-Za-z]", word))) or (
            match["dash"] and _mixes(word)
        ):  # not a digit in a word of another script, which looks like no id
            return _message(word, plain)
    return None


def lookalike_reference(raw: str, ids: set[str]) -> str | None:
    """Why ``raw`` names one of ``ids`` in letters that only look like it, or ``None``."""
    if raw.isascii():
        return None
    known = {clause_id.casefold(): clause_id for clause_id in ids}
    bold = {match["id"] for match in _BOLD.finditer(raw)}
    for word in _TOKEN.findall(raw):
        word = word.strip("_-")
        named = None if word.isascii() else known.get(in_ascii(word).casefold())
        if named is None:
            continue
        if re.search(r"\d", named) or word in bold or (len(named) > 1 and _mixes(word)):
            return _message(word, named)
    return None
