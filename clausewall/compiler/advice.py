"""Refusals that keep the author's own words: what was written, as the rule or rules to write.

Each function reads the clause as written (not normalized) and returns the whole refusal, or
``None`` if the sentence is not of its kind. A rule is offered only if it ``compiles``; an
approval with no age is offered with the gap marked ("within the last <N> <unit>") and checked
with the gap filled. Nothing here is compiled: the author writes the rule they mean.
"""

import re
from collections.abc import Callable

Compiles = Callable[[str], bool]

_AGE_GAP = "within the last <N> <unit>"
_APPROVES = re.compile(r"\b(?:approv|sign(?:ed)?[- ]?off)", re.IGNORECASE)
_PLACE = r"(?:in|on|to|from|against|during)"

# "Two different engineers must approve production deploys."
_MUST_APPROVE = re.compile(
    r"(?P<who>.+?)\s+(?:must|shall|should|have to|has to|needs? to)\s+(?:first\s+)?approve\b"
    r"(?P<what>.*)",
    re.IGNORECASE | re.DOTALL,
)
_MORE = re.compile(r"[;.]\s*\S|\bexpire", re.IGNORECASE)  # it says more than who approves what
# "Agents may X in staging, but not in production."
_BUT_NOT = re.compile(
    rf"(?P<who>.+?)\s+(?:may|can)\s+(?P<act>.+?)\s*,?\s+(?:but|and|though)\s+(?:not|never)\s+"
    rf"(?P<where>{_PLACE}\s+.+?)\s*\.?",
    re.IGNORECASE | re.DOTALL,
)
_TRAILING_PLACE = re.compile(r"\s+(?:in|on|to|from|against)\s+[^,]+?$", re.IGNORECASE)
# "Agents may X provided that Y", "... as long as Y"
_PROVIDED = re.compile(
    r"(?P<who>.+?)\s+(?:may|can)\s+(?P<act>.+?)\s*,?\s+(?:(?:but\s+)?only\s+)?"
    r"(?:provided(?:\s+that)?|providing(?:\s+that)?|as long as|so long as|on condition that)\s+"
    r"(?P<cond>.+?)\s*\.?",
    re.IGNORECASE | re.DOTALL,
)
_WITH_APPROVAL = re.compile(
    r"(?P<who>.+?)\s+(?:may|can)\s+(?P<act>.+?)\s*,?\s+(?:(?:but\s+)?only\s+)?with\s+"
    r"(?P<cond>(?:an?\s+|the\s+)?approval\s+.+?)\s*\.?",
    re.IGNORECASE | re.DOTALL,
)
_UNLESS = re.compile(
    r"(?P<core>.+?)\s*,?\s+unless\s+(?P<a>.+?)\s*,?\s+(?P<join>and|or)\s+(?P<b>.+?)\s*\.?",
    re.IGNORECASE | re.DOTALL,
)
_NEGATIVE = re.compile(r"\s*(?:no|not|never|only)\b", re.IGNORECASE)


def _with_age(rule: str) -> str:
    return f"{rule} {_AGE_GAP}."


def _offer(rule: str, compiles: Compiles) -> str | None:
    """``rule`` as a sentence if it compiles, or with the missing age marked, or ``None``."""
    rule = " ".join(rule.split())
    if compiles(f"{rule}."):
        return f"{rule}."
    if _APPROVES.search(rule) and compiles(_with_age(rule).replace("<N> <unit>", "30 minutes")):
        return _with_age(rule)
    return None


def must_approve(raw: str) -> str | None:
    """'Two engineers must approve X': the approval is written from the action's side."""
    match = _MUST_APPROVE.fullmatch(raw.strip())
    if match is None or _NEGATIVE.match(match["who"]) or _MORE.search(match["what"]):
        return None
    who = " ".join(match["who"].split())
    who = f"{who[:1].lower()}{who[1:]}"
    what = " ".join(match["what"].split()).rstrip(".")
    held = f" for '{what}'" if what else ""
    return (
        "An approval is written from the side of the action it holds"
        f"{held}: '<action> on <tiers> requires approval from {who}, neither of whom is the "
        f"requester, given {_AGE_GAP}.'"
    )


def forbidden_half(raw: str, compiles: Compiles) -> str | None:
    """'may X in staging, but not in production': the second half is the rule."""
    match = _BUT_NOT.fullmatch(raw.strip())
    if match is None or _NEGATIVE.match(match["who"]):
        return None
    act, where = match["act"], match["where"]
    during = where.lower().startswith("during")
    bare = act if during else _TRAILING_PLACE.sub("", act)
    rule = _offer(f"{match['who']} may not {bare} {where}", compiles)
    if rule is None:
        return None
    return (
        "This bullet states a permission and a prohibition. A call no rule restricts is already "
        f"allowed, so only the prohibition is a rule. Write it alone: '{rule}'"
    )


def conditional_permission(raw: str, compiles: Compiles) -> str | None:
    """'may X provided that Y', 'may X with approval from Y': the prohibition that Y lifts."""
    provided = _PROVIDED.fullmatch(raw.strip())
    match = provided or _WITH_APPROVAL.fullmatch(raw.strip())
    if match is None or _NEGATIVE.match(match["who"]):
        return None
    lifts = "unless" if provided else "without"
    cond = " ".join(match["cond"].split())
    denied = f"{match['who']} must not {match['act']} {lifts}"
    rule = _offer(f"{denied} {cond}", compiles)
    if provided and re.search(r"\bthat\s+exact\b", raw, re.IGNORECASE):  # "that" is the config's
        rule = _offer(f"{denied} that {cond}", compiles) or rule
    if rule is None:
        return None
    return (
        "This sentence grants a permission with a condition, and a rule can only restrict. If "
        f"the action is denied until the condition holds ('{cond}'), write it so: '{rule}'"
    )


def two_conditions(raw: str, compiles: Compiles) -> str | None:
    """'unless <evidence> and <approval>': one rule has one condition; both rules, as written."""
    match = _UNLESS.fullmatch(raw.strip())
    if match is None:
        return None
    rules = [_offer(f"{match['core']} unless {match[half]}", compiles) for half in ("a", "b")]
    if rules[0] is None or rules[1] is None:
        return None
    if match["join"].lower() == "or":
        return (
            "One rule has exactly one condition, and 'or' between two conditions cannot be "
            "split: two rules would require both. Choose the condition that must hold: "
            f"'{rules[0]}' or '{rules[1]}'"
        )
    return (
        "One rule has exactly one condition. Both conditions hold if each is a rule of its own, "
        f"so write two bullets: '{rules[0]}' and '{rules[1]}'"
    )
