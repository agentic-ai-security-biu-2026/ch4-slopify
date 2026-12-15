"""Sentences a refusal suggests, rendered from parsed slots, never cut out of the user's text.

A refusal that can name the rule the author most likely meant ("Agents may drop a database on
production" is refused; "No agent may drop a database on production." is what a rule can say)
prints that rule as a sentence. The sentence is built from the slot values (principal, actions,
scope) with the vocabulary's own phrases, which carry their articles ("drop a database"), and the
parser then reads it back: a suggestion is only offered if it compiles to exactly those slots.
"""

import re
from collections.abc import Mapping, Sequence

from clausewall.catalog import Catalog
from clausewall.compiler.lexicon import Lexicon

_NUMBERS = ("zero", "one", "two", "three", "four", "five")
_WHO = {"agent": "agent", "engineer": "engineer", "anyone": "one"}  # "No one may ..."


_HAS_CONDITION = re.compile(r" (?:unless|without|only|during|if|when|until|before|after) ")


def any_ban(text: str) -> str:
    """The prohibition with its slots open, for a sentence that cannot be rendered filled in; the
    condition of ``text``, if it has one, is said to stay."""
    ban = "'No <who> may <action> on <tiers>.'"
    return f"{ban} Keep the condition after it." if _HAS_CONDITION.search(text) else ban


def action_phrase(action: str, lexicon: Lexicon) -> str:
    """The first phrase the vocabulary gives ``action`` ("drop a database"), else the name as
    the grammar reads it literally: a group by its name, a tool as "call <tool>"."""
    phrases: Sequence[str] = lexicon.raw.get("actions", {}).get(action, ())
    if phrases:
        return str(phrases[0])
    return action if action[:1].isupper() else f"call {action}"


def listed(items: Sequence[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} or {items[-1]}"


def _targets_environment(actions: Sequence[str], catalog: Catalog) -> bool:
    return any(
        tool.resource_arg
        for name, tool in catalog.tools.items()
        for action in actions
        if name == action or action in catalog.group_closure(tool.group)
    )


def prohibition_sentence(
    slots: Mapping[str, object], lexicon: Lexicon, catalog: Catalog
) -> str | None:
    """'No <who> may <action> on <tiers>.' for filled ``principal``, ``actions`` and ``resource``
    slots; ``None`` if one is missing (a sentence with a gap is not a suggestion)."""
    principal, actions, resource = (slots.get(k) for k in ("principal", "actions", "resource"))
    if principal not in _WHO or not isinstance(actions, list | tuple) or not actions:
        return None
    names = [str(a) for a in actions]
    what = listed([action_phrase(a, lexicon) for a in names])
    if isinstance(resource, Mapping) and resource.get("tiers"):
        where = f" on {listed([str(t) for t in resource['tiers']])}"
    elif resource == "any":
        where = " on any environment" if _targets_environment(names, catalog) else ""
    else:
        return None
    return f"No {_WHO[str(principal)]} may {what}{where}."


def rule_sentence(
    kind: str | None, slots: Mapping[str, object], lexicon: Lexicon, catalog: Catalog
) -> str | None:
    """A filled rule of any kind as one sentence the grammar reads, its condition included;
    ``None`` if a slot is missing, so a suggestion never drops what lifts or limits the rule."""
    rule = prohibition_sentence(slots, lexicon, catalog)
    if rule is None or kind == "prohibition":
        return rule
    core = rule.removesuffix(".")
    if kind == "window":
        names = lexicon.raw.get("calendars", {}).get(slots.get("calendar"), ())
        return f"During the {names[0]}, {core[:1].lower()}{core[1:]}." if names else None
    condition = _lifted_by(kind, slots, lexicon)
    return f"{core} {condition}." if condition else None


def _lifted_by(kind: str | None, slots: Mapping[str, object], lexicon: Lexicon) -> str | None:
    if kind == "evidence":
        said = lexicon.raw.get("evidence", {}).get(slots.get("evidence"), ())
        return f"unless {said[0]}" if said else None
    age = slots.get("max_age")
    if not isinstance(age, Mapping):
        return None
    how_long = f"{age['value']} {age['unit']}"
    if kind == "elevation" and slots.get("session_bound"):
        return f"without an elevation granted to it less than {how_long} ago in its current session"
    approvers = slots.get("approvers")
    if kind != "approval" or not isinstance(approvers, Mapping):
        return None
    count, role = approvers["count"], approvers["role"]
    number = _NUMBERS[count] if 0 < count < len(_NUMBERS) else str(count)
    who = f"one {role}, other than the requester"
    if count != 1:
        whom = "neither" if count == 2 else "none"
        who = f"{number} different {role}s, {whom} of whom is the requester"
    return f"without approval from {who}, given within the last {how_long}"
