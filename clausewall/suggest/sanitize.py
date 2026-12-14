"""The user's sentence is untrusted input to a prompt: bounded, and stripped of invisible text.

Control and format characters (C0/C1 controls, bidi overrides, zero-width joiners, private use)
are removed, since a reader cannot see them but a model reads them; line and paragraph breaks
become spaces. Over-long input is refused, never truncated: a cut sentence can mean another rule.
"""

import re
import unicodedata

MAX_INPUT_CHARS = 600
_DROPPED = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})
_SPACES = frozenset({"Zl", "Zp"})
_DELIMITER = re.compile(r"<\s*/?\s*(?:sentence|rule|text)\b[^<>]*>?", re.IGNORECASE)


class InputError(ValueError):
    """The sentence cannot be used: empty, or longer than the cap."""


def clean_text(text: str) -> str:
    """``text`` without invisible characters, whitespace collapsed to single spaces."""
    kept = []
    for char in text:
        category = unicodedata.category(char)
        if char in "\t\n\r" or category in _SPACES:
            kept.append(" ")
        elif category not in _DROPPED:
            kept.append(char)
    return " ".join("".join(kept).split())


def clean_input(text: str, limit: int = MAX_INPUT_CHARS) -> str:
    """The sentence as it is put in the prompt; raises ``InputError``."""
    if len(text) > limit * 4:  # refuse before any work on a very large argument
        raise InputError(f"the sentence is longer than {limit} characters")
    cleaned = clean_text(text)
    # the prompt's own delimiters cannot be forged from inside the sentence
    cleaned = " ".join(_DELIMITER.sub(" ", cleaned).split())
    if not cleaned:
        raise InputError("the sentence is empty")
    if len(cleaned) > limit:
        raise InputError(f"the sentence is longer than {limit} characters ({len(cleaned)})")
    return cleaned
