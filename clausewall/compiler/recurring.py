"""Recurring time windows ("on Fridays", "outside business hours", "after 6pm"): always refused.

The gateway has no clock rule. The only time limit a rule can carry is the dated windows of a
calendar file the gateway loads, written "During <calendar>, no <who> may ...". A day of the week
or a time of day in a clause is therefore named in one plain question and cut out of the text the
parser reads, so the other questions are about the rest of the sentence instead of reading
"deploy on fridays" as an unknown action. Cutting is safe: the question alone refuses the clause.

The patterns run on normalized text (``Lexicon.norm``): lowercase words and commas, determiners
dropped, "hours" lemmatized to "hour", "18:00" split into "18 00".
"""

import re

_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?"
_PART = (
    r"week ?days?|week ?ends?|week ?nights?|nights?|nightly|overnight|evenings?|mornings?"
    r"|afternoons?|midnight|noon|lunchtime|daily"
    r"|(?:business|office|working|work|opening|peak|off|core) hour|after hour|outside hour"
)
_CLOCK = (
    r"\d{1,2}(?: \d{2})? ?(?:am|pm)"  # 6pm, 6 pm, 6 30 pm
    r"|(?:[01]?\d|2[0-3]) [0-5]\d"  # 18:00, written "18 00" once normalized
    r"|\d{1,2} o clock"
)
_TIME = rf"(?:{_DAY}|{_PART}|{_CLOCK})"
_LEAD = (
    r"(?:on|every|at|during|outside|outside of|after|before|in|over|between|from|until|till"
    r"|through|by|past)"
)
_JOIN = r"(?:and|or|to|through|until|till)"
_WINDOW = re.compile(rf"(?:^| )(?:{_LEAD} )?{_TIME}(?:(?: ,)?(?: {_JOIN})? {_TIME})*(?= |$)")

QUESTION = (
    "{phrases}: recurring time windows (a day of the week or a time of day) are not "
    "supported. A rule can only be limited to the dated windows of a calendar file the gateway "
    "loads, written 'During <calendar>, no <who> may ...'. Drop the time, or put those dates "
    "in a calendar file and name it."
)


def recurring_windows(text: str) -> tuple[list[str], str]:
    """The recurring-window phrases in normalized ``text``, and ``text`` with them cut out."""
    found = [match.group().strip() for match in _WINDOW.finditer(text)]
    if not found:
        return [], text
    rest = " ".join(_WINDOW.sub(" ", text).split())
    rest = re.sub(r"(?:, )+(?=,)", "", rest)  # ", ," left where a phrase was cut
    return found, rest.strip(" ,")


def question(found: list[str]) -> str:
    return QUESTION.format(phrases=", ".join(f"'{phrase}'" for phrase in found))
