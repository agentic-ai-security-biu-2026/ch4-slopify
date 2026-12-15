"""Words that leave open whether a rule holds each thing or only several at once: asked.

"Agents may not all deploy" can forbid every deploy or only a deploy by all of them; "may not
restart all services" can forbid any restart or only restarting everything; "may not drop A and
update B" can forbid each or only both. The strict reading is never picked silently: the question
says how to write each thing covered. Where the plain reading is each one ("All deploys to
production require approval", "production and staging") nothing is asked; actions joined with
"and" that a rule holds (not forbids) are read one by one, which the read-back lists as assumed.

"This", "that" and "its" before a place or an object point at one thing the gateway does not
know, so they are asked about too ("restart its service").

A condition after a comma-separated place ("to staging, or to production during a freeze") can
hold for both places or only for the last one, so that is asked about as well.
"""

import re

from clausewall.compiler.lexicon import Lexicon

_ALL = r"(?P<q>all|every|each|both)"
_ALL_WHO = re.compile(
    rf"(?:.* , )?(?P<said>{_ALL} (?P<who>[a-z ]+?) (?:(?:may|can) not|cannot"
    r"|(?:is|are) not (?:allowed|permitted) to)) "
)
_ALL_LEADS = re.compile(rf"{_ALL}(?= |$)")
_ALL_INSIDE = re.compile(rf"(?<= ){_ALL}(?: \S+)?(?= |$)")
_EVERY_PLACE = re.compile(r"(?:^| )(?:on|to|in|against) (?:any|every|all) (?:environment|tier)\b")
_POINTER = r"(?:its|their|his|her|my|your|this|that|these|those)"
# the part of the sentence before the rule's condition: "that exact configuration" is read there
_CONDITION = re.compile(
    r"\b(?:unless|without|only\s+(?:with|if|when)|requires?\s+approval|needs?\s+approval)\b.*",
    re.IGNORECASE | re.DOTALL,
)
_TRAILING = (
    r"during|while|when|whenever|if|unless|without|until|till|before|after|except|only|outside"
)
_LEADING_UNLESS = re.compile(r"^\s*(?:unless|without)\b[^,]*,", re.IGNORECASE)


def all_agents_question(text: str) -> str | None:
    """'All agents may not deploy' (normalized): none of them, or not all of them?"""
    match = _ALL_WHO.match(f"{text} ")
    if match is None:
        return None
    return (
        f"'{match['said']} ...' can forbid it to each of them, or only to all of them together, "
        "and which is meant is never guessed. If each one is forbidden, write 'No "
        f"{match['who']} may ...'."
    )


def leads_with_all(act: str) -> bool:
    return _ALL_LEADS.match(act) is not None and " " in act


def all_question(act: str, *, leading: bool) -> str | None:
    """'all', 'every', 'each' or 'both' in the action phrase ``act``: each, or only all at once?
    ``leading``: is it asked about as the first word too ("may not all deploy")?"""
    if leading and (first := _ALL_LEADS.match(act)):
        return (
            f"'{first['q']}' after 'may' or 'may not' can mean each of them, or only that they "
            "may not all do it (some may), and which is meant is never guessed. How many do it "
            "is not something the gateway counts. If each one is forbidden, write 'No <who> may "
            "<action> on <tiers>.'"
        )
    inside = _ALL_INSIDE.search(_EVERY_PLACE.sub(" ", act))
    if inside is None:
        return None
    return (
        f"'{inside.group().strip()}' can mean any one of them, or only all of them at once, and "
        "which is meant is never guessed. The gateway decides one call at a time: if any one of "
        f"them is covered, write 'any' instead of '{inside['q']}'."
    )


def and_question(act: str) -> str:
    """'may not drop A and update B': each forbidden, or only the two together?"""
    return (
        f"'{act}' joins actions with 'and' under a prohibition: it can forbid each of them, or "
        "only doing them together, and which is meant is never guessed. If each one is "
        "forbidden, join them with 'or'."
    )


def trailing_condition_question(raw: str, lexicon: Lexicon) -> str | None:
    """'to staging, or to production during a freeze': is staging covered only in the freeze?"""
    tiers = "|".join(re.escape(t) for t in sorted(lexicon.tables["tiers"], key=len, reverse=True))
    # a verb after the last place ("... are forbidden during") makes the condition shared
    shared = r"(?:is|are|may|must|can|cannot|should|has|have|needs?|requires?)"
    split = re.compile(
        rf"(?P<before>[^,]*\b(?:{tiers})\b[^,]*),\s*(?:or|and|nor|plus|as\s+well\s+as)\b"
        rf"(?:(?!\b{shared}\b)[^,])*\b(?:{tiers})\b(?:(?!\b{shared}\b)[^,])*?"
        rf"\b(?P<condition>{_TRAILING})\b",
        re.IGNORECASE,
    )
    listed = re.compile(rf"\s*(?:{tiers})(?:\s+environments?)?\s*", re.IGNORECASE)
    for match in split.finditer(raw):
        if match.start() and listed.fullmatch(match["before"]):
            continue  # "development, staging, or production during ...": one plain list
        return (
            f"The part from '{match['condition']}' on comes after a comma and a second place: it "
            "can hold for both places or only for the last one, and which is meant is never "
            "guessed. If for both, join the places without the comma ('on staging or "
            "production'). If only for the last, write two bullets."
        )
    return None


def pointer_question(raw: str, lexicon: Lexicon) -> str | None:
    """'its production service', 'that environment' in the rule itself: which one is not known."""
    rule = _CONDITION.sub("", _LEADING_UNLESS.sub("", raw))
    tiers = "|".join(re.escape(t) for t in sorted(lexicon.tables["tiers"], key=len, reverse=True))
    pattern = rf"\b(?P<word>{_POINTER})\s+(?P<thing>(?:(?:{tiers})\s+)?[a-z]+)\b"
    nouns = lexicon.objects | {"environment"}
    heads = {noun.split()[0] for noun in nouns} | set(lexicon.tables["tiers"])
    for match in re.finditer(pattern, rule, re.IGNORECASE):
        if heads & set(lexicon.norm(match["thing"]).split()[-1:]):
            said = " ".join(match.group().split())
            return (
                f"'{said}' points at one particular thing, and the gateway does not know which: "
                "a rule covers every such call on the tiers it names. If that is meant, write "
                f"'any {' '.join(match['thing'].split())}'."
            )
    return None
