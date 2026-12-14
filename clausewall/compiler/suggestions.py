"""Sentences a refusal suggests, rendered from parsed slots, never cut out of the user's text.

A refusal that can name the rule the author most likely meant ("Agents may drop a database on
production" is refused; "No agent may drop a database on production." is what a rule can say)
prints that rule as a sentence. The sentence is built from the slot values (principal, actions,
scope) with the vocabulary's own phrases, which carry their articles ("drop a database"), and the
parser then reads it back: a suggestion is only offered if it compiles to exactly those slots.
"""

from collections.abc import Mapping, Sequence

from clausewall.catalog import Catalog
from clausewall.compiler.lexicon import Lexicon

_WHO = {"agent": "agent", "engineer": "engineer", "anyone": "one"}  # "No one may ..."


def action_phrase(action: str, lexicon: Lexicon) -> str:
    """The first phrase the vocabulary gives ``action`` ("drop a database"), else the name as
    the grammar reads it literally: a group by its name, a tool as "call <tool>"."""
    phrases: Sequence[str] = lexicon.raw.get("actions", {}).get(action, ())
    if phrases:
        return str(phrases[0])
    return action if action[:1].isupper() else f"call {action}"


def _listed(items: Sequence[str]) -> str:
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
    what = _listed([action_phrase(a, lexicon) for a in names])
    if isinstance(resource, Mapping) and resource.get("tiers"):
        where = f" on {_listed([str(t) for t in resource['tiers']])}"
    elif resource == "any":
        where = " on any environment" if _targets_environment(names, catalog) else ""
    else:
        return None
    return f"No {_WHO[str(principal)]} may {what}{where}."
