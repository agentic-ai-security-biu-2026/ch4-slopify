"""A cheap check of a proposal against the user's own words: tiers, numbers, polarity, condition.

The grammar checks that a proposal is a rule; it cannot check that it is *the user's* rule (a
model turned "in production" into "on staging", and the grammar accepted it). This compares
what a word list can read in the original sentence (English, and Hebrew where noted): the
environment tiers it names, the numbers it states (digits and number words), whether it has any
word that forbids or restricts at all ("Agents may deploy to staging" has none, so a proposal,
which always restricts, reverses it), and whether it states a condition or exception ("unless",
"except", "only", "but", "without") that the proposal dropped, or the proposal adds one the
sentence never states. Two reversals a word list can also see: a tier the sentence excludes ("in
staging, not production"; "except", "other than", "outside", "non-", "with the exception of",
"save for", "besides", "apart from") that the proposal covers, and a sentence that negates twice
("It is not true that agents may not ...") or negates a prohibition ("not forbidden from",
"aren't prohibited", "Nothing stops"), which grants. Three more: an allow-list ("Only engineers
may ...") proposed as a rule on the principal it permits; a tier one part of the sentence
permits ("Agents may deploy to staging but never to production") that the proposal forbids; and,
given the catalog, an action read as a group of several tools, with the tools the sentence never
names ("deploy" is the group Deploy, which also covers update_config). A disagreement is printed
as a WARNING, one short line each; an agreement proves nothing, and the proposal is still
labelled as unchecked in meaning.
"""

import re
from collections.abc import Iterable

from clausewall.catalog import Catalog
from clausewall.compiler.ir import (
    AnyRule,
    ApprovalRule,
    ElevationRule,
    EnvironmentScope,
    EvidenceRule,
)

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


# a word that forbids or restricts; any one of them makes the sentence a restriction
_RESTRICT_EN = re.compile(
    r"\b(?:no|not|never|nobody|none|nothing|cannot|\w+n['\u2019]?t|forbid\w*|prohibit\w*|ban|"
    r"banned|bars?|barred|block\w*|den(?:y|ied|ies)|disallow\w*|must|shall|require\w*|"
    r"needs?|only|unless|without|stop|prevent\w*|restrict\w*)\b",
    re.IGNORECASE,
)
_RESTRICT_HE = ("אסור", "לא", "אין", "אל", "אף", "רק", "חייב", "חייבים", "צריך", "צריכים", "ללא",
                "בלי", "למנוע", "חסום", "אלא")  # fmt: skip
# a condition or exception on the rule
_CONDITION_EN = re.compile(
    r"\b(?:unless|except|excepting|only|but|without|if|provided|as long as|other than|"
    r"with the exception of|save for|besides|apart from)\b",
    re.IGNORECASE,
)
_CONDITION_HE = ("אלא", "חוץ", "מלבד", "רק", "אבל", "בלי", "ללא", "בתנאי", "אם", "לולא")
_HE_PREFIXES = "והשכלבמ"  # one-letter prefixes a Hebrew word may carry ("ולא", "שרק")


# a tier word right after a word that excludes it: "not production", "except on staging"
_EXCLUDE_EN = (
    r"(?:\bnot|\bexcept|\bexcluding|\bother than|\boutside(?: of)?|\bnon-?|"
    r"\bwith the exception of|\bsave for|\bbesides|\bapart from)"
    r"(?:\s+(?:in|on|to|the|for|any))*\s*"
)
_EXCLUDE_HE = ("לא", "חוץ", "מלבד", "למעט")
# "it is not true that ... not": a negation of a negation, which grants
_DOUBLE_EN = re.compile(
    r"\bnot\s+(?:true|the\s+case|so)\b.*?\b(?:no|not|never|cannot|\w+n['\u2019]?t)\b",
    re.IGNORECASE,
)
_DOUBLE_HE = re.compile(r"לא\s+נכון\s+ש.*?(?:\bלא\b|אסור|אין)")


def _hebrew_words(text: str, words: Iterable[str]) -> list[str]:
    """The words of ``words`` that stand in ``text`` as whole tokens, a prefix or two allowed."""
    tokens = re.findall(r"[\u0590-\u05ff']+", text)
    wanted = set(words)
    found = []
    for token in tokens:
        for cut in range(3):
            if token[cut:] in wanted and all(c in _HE_PREFIXES for c in token[:cut]):
                found.append(token[cut:])
                break
    return found


def sentence_restricts(text: str) -> bool:
    """Does the sentence have any word that forbids or restricts?"""
    return bool(_RESTRICT_EN.search(text) or _hebrew_words(text, _RESTRICT_HE))


def sentence_conditions(text: str) -> list[str]:
    """The condition and exception words the sentence states, in order."""
    found = [m.group().lower() for m in _CONDITION_EN.finditer(text)]
    return found + _hebrew_words(text, _CONDITION_HE)


def rule_condition(rule: AnyRule) -> str | None:
    """What lifts the proposed rule, in words; None if nothing does."""
    match rule:
        case ApprovalRule():
            return "approvals"
        case ElevationRule():
            return "an elevation"
        case EvidenceRule():
            return "recorded evidence"
    return None


def sentence_tiers(text: str) -> set[str]:
    lower = text.lower()
    found = {tier for word, tier in _TIERS_EN.items() if re.search(rf"\b{word}\b", lower)}
    return found | {tier for word, tier in _TIERS_HE.items() if word in text}


def excluded_tiers(text: str) -> set[str]:
    """The tiers the sentence names only to exclude them ("not production", "except staging")."""
    lower = text.lower()
    found = {
        tier for word, tier in _TIERS_EN.items() if re.search(rf"{_EXCLUDE_EN}{word}\b", lower)
    }
    for word, tier in _TIERS_HE.items():
        for lead in _EXCLUDE_HE:
            if re.search(rf"{lead}\s+\S{{0,3}}{word}", text):
                found.add(tier)
    return found


def negates_twice(text: str) -> bool:
    """'It is not true that agents may not ...': the outer negation cancels the inner one."""
    return bool(_DOUBLE_EN.search(text) or _DOUBLE_HE.search(text))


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


# "Agents are not forbidden from ...", "Nothing stops agents from ...": restriction words that
# grant; the sentence is a permission however many of them it has
_GRANTS_EN = re.compile(
    r"(?:\bnot|\b\w+n['\u2019]?t|\bnever)\s+(?:be\s+)?(?:forbidden|prohibited|banned|barred|"
    r"blocked|restricted|stopped|prevented|disallowed)\b"
    r"|\bnothing\s+(?:stops|prevents|forbids|blocks|bars|restricts)\b",
    re.IGNORECASE,
)
# "Only engineers may ...": an allow-list, which permits the principal it names
_ONLY_WHO = re.compile(r"\bonly\s+(?:the\s+)?(agent|engineer)s?\b", re.IGNORECASE)
_COVERS = {"agent": {"agent"}, "engineer": {"engineer"}, "anyone": {"agent", "engineer"}}
# a clause of the sentence that permits: "Agents may deploy to staging" (in "... but never ...")
_PERMITS = re.compile(r"\b(?:may|can|is allowed to|are allowed to)\b", re.IGNORECASE)
_NEGATES = re.compile(r"\b(?:no|not|never|cannot|nobody|\w+n['\u2019]?t)\b", re.IGNORECASE)
_PARTS = re.compile(r"\bbut\b|\bwhile\b|[;,]", re.IGNORECASE)
_SHOWN = 3  # tools a group warning lists before "and N more"


def sentence_grants(text: str) -> bool:
    """Does the sentence read as a permission: no restriction word, or one negated?"""
    return not sentence_restricts(text) or bool(_GRANTS_EN.search(text))


def allowed_principal(text: str) -> str | None:
    """'Only engineers may ...': the principal the allow-list permits, if any."""
    found = _ONLY_WHO.search(text)
    return found.group(1).lower() if found else None


def permitted_tiers(text: str) -> set[str]:
    """Tiers named in a part of the sentence that permits ('Agents may deploy to staging but
    never to production' permits staging)."""
    found: set[str] = set()
    for part in _PARTS.split(text):
        if _PERMITS.search(part) and not _NEGATES.search(part):
            found |= sentence_tiers(part)
    return found


def _meaning_warnings(original: str, rule: AnyRule) -> list[str]:
    """Polarity and condition: the reversals a grammar check cannot see."""
    if negates_twice(original):
        return ["WARNING: your sentence negates twice, so it grants; the rule restricts."]
    if sentence_grants(original):
        return ["WARNING: your sentence reads as a permission; the rule restricts."]
    allowed = allowed_principal(original)
    if allowed is not None and allowed in _COVERS[rule.principal]:
        return [f"WARNING: 'only {allowed}s' permits {allowed}s; the rule forbids them (inverted)."]
    said, lifted = sentence_conditions(original), rule_condition(rule)
    if allowed is not None:
        said = [word for word in said if word != "only"]  # the allow-list, not a condition
    if said and lifted is None:
        return [f"WARNING: your sentence states a condition ('{said[0]}'); nothing lifts the rule."]
    if not said and lifted is not None:
        return [f"WARNING: the rule is lifted by {lifted}; your sentence states no condition."]
    return []


def _said(word: str, words: set[str]) -> bool:
    """``word`` or a form of it ('deploying', 'configs') is among ``words``."""
    return any(w.startswith(word) for w in words)


def group_warnings(original: str, rule: AnyRule, catalog: Catalog) -> list[str]:
    """An action read as a group adds every tool in it: the tools the sentence never names."""
    words = set(re.findall(r"[a-z]+", original.lower()))
    lines = []
    for action in sorted(rule.actions):
        tools = sorted(
            name
            for name, tool in catalog.tools.items()
            if action in catalog.group_closure(tool.group)
        )
        named_group = action.lower() in words and action.lower() not in catalog.tools
        added = [t for t in tools if not all(_said(part, words) for part in t.split("_"))]
        if len(tools) > 1 and added and not named_group:
            more = len(added) - _SHOWN
            listed = ", ".join(added[:_SHOWN]) + (f" and {more} more" if more > 0 else "")
            lines.append(f"WARNING: '{action}' is a group; it also covers {listed}.")
    return lines


def _permitted_and_proposed(original: str, proposed: set[str]) -> set[str]:
    """Tiers a part of a restricting sentence permits and the rule covers; none for a sentence
    that grants as a whole or an allow-list (each warned about on its own)."""
    if sentence_grants(original) or allowed_principal(original):
        return set()
    return permitted_tiers(original) & proposed


def warnings(
    original: str, rule: AnyRule, all_tiers: Iterable[str], catalog: Catalog | None = None
) -> list[str]:
    """WARNING lines, one short line each, where the proposal disagrees with a tier or number the
    sentence states, with its polarity or its condition, inverts its allow-list, forbids a tier
    it permits, or (given ``catalog``) widens an action to a group (module docstring)."""
    lines = _meaning_warnings(original, rule)
    said, proposed = sentence_tiers(original), rule_tiers(rule, all_tiers)
    if excluded := excluded_tiers(original) & proposed:
        lines.append(f"WARNING: your sentence excludes {_names(excluded)}; the rule covers it.")
    elif permitted := _permitted_and_proposed(original, proposed):
        lines.append(f"WARNING: your sentence permits {_names(permitted)}; the rule forbids it.")
    elif said and said != proposed:
        lines.append(
            f"WARNING: your sentence names {_names(said)}; the rule covers {_names(proposed)}."
        )
    numbers, stated = sentence_numbers(original) - {1}, rule_numbers(rule)
    if numbers and numbers != stated:
        lines.append(
            f"WARNING: your sentence states {_names(numbers)}; the rule uses {_names(stated)}."
        )
    return [*lines, *(group_warnings(original, rule, catalog) if catalog else [])]
