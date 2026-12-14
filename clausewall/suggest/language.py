"""Which language to translate the read-back into, worked out without any model.

The translation call must never see the user's sentence (it is untrusted text), so its target
language is named here: given on the command line, or read off the script the sentence is
written in. A script several languages share (Latin, Cyrillic) names no language, and then the
operator must name it.
"""

import re
import unicodedata

_SCRIPTS = {  # first word of a letter's Unicode name -> the language written in that script
    "HEBREW": "Hebrew",
    "ARABIC": "Arabic",
    "GREEK": "Greek",
    "HANGUL": "Korean",
    "HIRAGANA": "Japanese",
    "KATAKANA": "Japanese",
    "THAI": "Thai",
    "GEORGIAN": "Georgian",
    "ARMENIAN": "Armenian",
}
LANGUAGE = re.compile(r"[A-Za-z][A-Za-z ()-]{0,39}")  # what --translate accepts as a name


def script_language(text: str) -> str | None:
    """The one language ``text``'s non-ASCII letters name; ``None`` if none or several."""
    found = {
        _SCRIPTS.get(unicodedata.name(c, "").split(" ", 1)[0])
        for c in text
        if c.isalpha() and not c.isascii()
    }
    return found.pop() if len(found) == 1 and None not in found else None


def language_name(value: str) -> str:
    """``value`` as a language name for the prompt, or ValueError."""
    name = " ".join(value.split())
    if not LANGUAGE.fullmatch(name):
        raise ValueError(f"{value!r} is not a language name (ASCII letters, up to 40)")
    return name
