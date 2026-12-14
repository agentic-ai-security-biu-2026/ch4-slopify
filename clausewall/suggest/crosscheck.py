"""A cheap check of a proposal against the user's own words: tiers and numbers only.

The grammar checks that a proposal is a rule; it cannot check that it is *the user's* rule (a
model turned "in production" into "on staging", and the grammar accepted it). This compares the
two things a word list can read with certainty in the original sentence: the environment tiers it
names (English, and the Hebrew words for production, staging and development) and the numbers it
states (digits, English and Hebrew number words). A disagreement is printed as a WARNING; an
agreement proves nothing, and the proposal is still labelled as unchecked in meaning.
"""

import re
from collections.abc import Iterable

from clausewall.compiler.ir import AnyRule, ApprovalRule, ElevationRule, EnvironmentScope

_TIERS_EN = {
    "production": "production",
    "prod": "production",
    "staging": "staging",
    "development": "development",
    "dev": "development",
}
# Hebrew attaches prepositions to the word ("בייצור" = in production): matched as substrings
_TIERS_HE = {
    "ייצור": "production",
    "פרודקשן": "production",
    "פרודקשין": "production",
    "סטייג'ינג": "staging",
    "סטייגינג": "staging",
    "פיתוח": "development",
}
# "one" and "אחד" are left out: "no one" / "אף אחד" are not counts
_NUMBERS_EN = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty-five": 45, "sixty": 60,
}  # fmt: skip
_NUMBERS_HE = {  # longest first, each match cut out before shorter words are tried
    "חמש עשרה": 15, "ארבעים וחמש": 45, "שלושים": 30, "עשרים": 20, "שישים": 60, "ארבעים": 40,
    "שתיים": 2, "שניים": 2, "שני": 2, "שתי": 2, "שלושה": 3, "שלוש": 3, "ארבעה": 4, "ארבע": 4,
    "חמישה": 5, "חמש": 5, "עשרה": 10, "עשר": 10,
}  # fmt: skip


def sentence_tiers(text: str) -> set[str]:
    lower = text.lower()
    found = {tier for word, tier in _TIERS_EN.items() if re.search(rf"\b{word}\b", lower)}
    return found | {tier for word, tier in _TIERS_HE.items() if word in text}


def sentence_numbers(text: str) -> set[int]:
    lower = text.lower()
    found = {int(d) for d in re.findall(r"\d+", lower)}
    found |= {n for word, n in _NUMBERS_EN.items() if re.search(rf"\b{word}\b", lower)}
    for word in sorted(_NUMBERS_HE, key=len, reverse=True):
        if word in text:
            found.add(_NUMBERS_HE[word])
            text = text.replace(word, " ")
    return found


def rule_tiers(rule: AnyRule, all_tiers: Iterable[str]) -> set[str]:
    if isinstance(rule.resource, EnvironmentScope):
        return set(rule.resource.tiers)
    return set(all_tiers)


def rule_numbers(rule: AnyRule) -> set[int]:
    found: set[int] = set()
    if isinstance(rule, ApprovalRule):
        found |= {rule.approvers.count, rule.max_age.value}
    if isinstance(rule, ElevationRule):
        found.add(rule.max_age.value)
    return found - {1}  # "an engineer" states 1 without a number word


def _names(items: Iterable[object]) -> str:
    return ", ".join(str(i) for i in sorted(items, key=str)) or "none"


def warnings(original: str, rule: AnyRule, all_tiers: Iterable[str]) -> list[str]:
    """WARNING lines where the proposal disagrees with a tier or number the sentence states."""
    lines = []
    said, proposed = sentence_tiers(original), rule_tiers(rule, all_tiers)
    if said and said != proposed:
        lines.append(
            f"WARNING: your sentence names the tier(s) {_names(said)}, but the proposed rule "
            f"applies to {_names(proposed)}. Do not sign it until they match."
        )
    numbers, stated = sentence_numbers(original) - {1}, rule_numbers(rule)
    if numbers and numbers != stated:
        lines.append(
            f"WARNING: your sentence states the number(s) {_names(numbers)}, but the proposed "
            f"rule uses {_names(stated)}. Do not sign it until they match."
        )
    return lines
