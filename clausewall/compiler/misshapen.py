"""Sentence shapes the grammar recognizes only to refuse them, with the reason and a fix.

Without this step such a sentence fails slot by slot, and the questions blame the wrong slot
("'production database' is not a principal I know" for a passive). Each shape here is detected
on the normalized sentence before any slot is read, and refused with one question that says what
is wrong and, where the slots can be read, a rule the grammar compiles (``suggest``, built by
the parser from slots and read back before it is offered):

- two rules in one bullet ("No agent may X, and no agent may Y");
- the passive with an agent ("Production databases must not be dropped by agents") or a
  negated passive with none ("Databases must not be dropped");
- an instruction to a person ("Never let an agent X");
- "It is forbidden for agents to X";
- an exemption ("X does not require approval ...");
- "Not even engineers may X", which implies a rule for everyone else.

"No configuration may be deployed ..." (no agent named) is not misshapen: it binds anyone, as the
real runbook's P3b does.
"""

import re
from collections.abc import Callable, Mapping

Suggest = Callable[[str, str], str | None]  # (who phrase, action phrase) -> a compiling rule

_MODAL = r"(?:may|must|shall|cannot|can)"
_COMPOUND = re.compile(
    rf" (?:,|;)(?: and| but| or)? (?=(?:no )?(?:\S+ ){{1,3}}?{_MODAL} )"
    rf"| (?:and|but) (?=no (?:\S+ ){{1,3}}?{_MODAL} )"
)
_RAW_COMPOUND = re.compile(
    rf"\s*[,;]\s*(?:(?:and|but|or)\s+)?(?=(?:no\s+)?(?:\w+\s+){{1,4}}?{_MODAL}\b)"
    rf"|\s+(?:and|but)\s+(?=no\s+(?:\w+\s+){{1,4}}?{_MODAL}\b)",
    re.IGNORECASE,
)
_PASSIVE = re.compile(
    rf"(?P<neg>no )?(?P<obj>.+?) {_MODAL}(?P<not> not| never)? be (?P<verb>\S+)(?P<rest>.*)"
)
_LET = re.compile(r"(?:never|do not|don t) (?:let|allow|permit) (?P<rest>.+)")
_FORBIDDEN_FOR = re.compile(
    r"it is (?:forbidden|prohibited|not allowed|not permitted) for (?P<who>.+?) to (?P<act>.+)"
)
_EXEMPTION = re.compile(r"\b(?:do|does)(?: not| n t) (?:require|need)\b")
_NOT_EVEN = re.compile(rf"not even (?P<who>.+?) {_MODAL} (?P<act>.+)")
_MARKER_TAIL = re.compile(r" (?:unless|without|only with|during|,) .*$")
_GENERIC = "'No <who> may <action> on <tiers>.'"


def _sentence(text: str) -> str:
    text = text.strip().rstrip(".").strip()
    return f"{text[:1].upper()}{text[1:]}."


def _fix(rule: str | None, fallback: str) -> str:
    return f"'{rule}'" if rule else fallback


def _split_principal(words: list[str], principals: Mapping[str, str]) -> tuple[str, str] | None:
    """'agent drop database ...' as ('agent', 'drop database ...'), the longest principal first."""
    for size in (3, 2, 1):
        if len(words) > size and " ".join(words[:size]) in principals:
            rest = words[size:]
            return " ".join(words[:size]), " ".join(rest[1:] if rest[0] == "to" else rest)
    return None


def _compound(text: str, raw: str) -> str | None:
    match = _COMPOUND.search(text)
    if match is None or not re.search(rf"\b{_MODAL}\b", text[: match.start()]):
        return None
    parts = [p for p in _RAW_COMPOUND.split(raw.strip(), maxsplit=1) if p.strip()]
    halves = " and ".join(f"'{_sentence(p)}'" for p in parts) if len(parts) == 2 else ""
    split = f"Split it into two bullets: {halves}" if halves else "Split it into two bullets."
    return f"This bullet states two rules, but one bullet compiles to one rule. {split}"


def _passive(text: str, principals: Mapping[str, str], suggest: Suggest) -> str | None:
    match = _PASSIVE.fullmatch(_MARKER_TAIL.sub("", text))
    if match is None or match["obj"] in principals:
        return None
    rest = match["rest"]
    by = re.search(r" by (?P<who>.+?)(?= on | to | in | against |$)", rest)
    if by is None and (match["neg"] or not match["not"]):
        return None  # "No configuration may be deployed ...": binds anyone, and reads as such
    if by is not None and by["who"] not in principals:
        return None
    who = by["who"] if by else "one"
    rest = rest[: by.start()] + rest[by.end() :] if by else rest
    rule = suggest(who, f"{match['verb']} {match['obj']}{rest}")
    named = (
        "names no one, so it would bind anyone" if by is None else "puts the one restricted last"
    )
    return (
        f"This sentence is passive, which the grammar does not read: it {named}, and who a "
        f"rule restricts is never guessed. Write it actively: {_fix(rule, _GENERIC)}"
    )


def misshapen(text: str, raw: str, principals: Mapping[str, str], suggest: Suggest) -> str | None:
    """Why the normalized sentence ``text`` (written ``raw``) has a refused shape, with a fix;
    ``None`` if it has none of them."""
    if found := _compound(text, raw):
        return found
    if let := _LET.fullmatch(text):
        split = _split_principal(let["rest"].split(), principals)
        rule = suggest(*split) if split else None
        return (
            "'Never let ...' is an instruction to a person, not a rule about a call. Write the "
            f"prohibition itself: {_fix(rule, _GENERIC)}"
        )
    if forbidden := _FORBIDDEN_FOR.fullmatch(text):
        rule = suggest(forbidden["who"], forbidden["act"])
        return (
            "'It is forbidden for <who> to ...' is not a shape the grammar reads. Make the one "
            f"restricted the subject: {_fix(rule, _GENERIC)}"
        )
    if _EXEMPTION.search(text):
        return (
            "'does not require approval' states an exemption, but a rule can only add a "
            "restriction: a call no rule restricts is already allowed. Delete this bullet; if "
            "another rule holds these calls, narrow that rule instead."
        )
    if even := _NOT_EVEN.fullmatch(text):
        everyone = suggest("one", even["act"])
        only = suggest(even["who"], even["act"])
        also = f" (or {_fix(only, '')} if only {even['who']}s are meant)" if only else ""
        return (
            f"'Not even {even['who']}s may ...' implies the rule binds everyone, and that is "
            f"never guessed. Say who it binds: {_fix(everyone, _GENERIC)}"
            f"{also}."
        )
    return _passive(text, principals, suggest)
