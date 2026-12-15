"""Sentence shapes the grammar recognizes only to refuse them, with the reason and a fix.

Without this step such a sentence fails slot by slot, and the questions blame the wrong slot
("'production database' is not a principal I know" for a passive). Each shape here is detected
on the normalized sentence before any slot is read, and refused with one question that says what
is wrong and, where the slots can be read, a rule the grammar compiles (``suggest``, built by
the parser from slots and read back before it is offered):

- two rules in one bullet ("No agent may X, and no agent may Y"), or a rule followed by a
  permission ("No agent may X, but may Y": the permission is dropped, not split off);
- a passive that grants ("... may be dropped by agents"), negates twice or names an unknown
  principal ("... by contractors"): refused with no rule filled in, never with the prohibition
  (its reverse). A clear negated passive is read actively (``everyday``); one whose verb the
  vocabulary does not have is refused here, and a rule offered for it keeps its condition;
- "No agent and engineer may ...": each of them, or only the two together;
- an instruction to a person ("Never let an agent X");
- "It is forbidden for agents to X";
- an exemption ("X does not require approval ...");
- "Not even engineers may X", which implies a rule for everyone else;
- "Neither X nor Y may ..." where X and Y are not together every principal (that case is read as
  "No one may ...", in ``rewrites``): one rule restricts one principal;
- a rule and then a permission split by ';', '.' or 'but' ("...; engineers may", "... But two
  engineers may approve it", which points to the approval form);
- when the rule holds, said in a sentence of its own ("... This applies during a change freeze");
- "<who> may only <action> ... with an elevation ...": 'only' may limit the action or the places
  as well as the condition, so it is refused with the elevation shape, 'only' moved;
- "<who> may only <action> ... if <condition>", "<who> may <action> only if <condition>" (also
  when, after, once; can, must, "are only allowed to"): refused for the same reason, with the
  prohibition "<who> must not <action> ... unless <condition>";
- any other second sentence in the bullet ("No agent may drop a table. Truncate is fine."): one
  sentence per bullet, so a note is never read as words of the rule;
- "must run the safety checks before ...", "without first running the safety checks": the
  gateway records that the checks passed, which is the evidence shape.

"No configuration may be deployed ..." (no agent named) is not misshapen: it binds anyone, as the
real runbook's P3b does.
"""

import re
from collections.abc import Callable, Mapping

from clausewall.compiler.suggestions import any_ban

Compiles = Callable[[str], bool]
Suggest = Callable[[str, str], str | None]  # (who phrase, action phrase) -> a compiling rule

_MODAL = r"(?:may|must|shall|cannot|can)"  # "can" and "cannot" only in the raw text
_COMPOUND = re.compile(
    rf" (?:,|;)(?: and| but| or)? (?=(?:no )?(?:\S+ ){{1,3}}?{_MODAL}(?: |$))"
    rf"| (?:and|but) (?=no (?:\S+ ){{1,3}}?{_MODAL} )"
    rf"| but (?=(?:\S+ ){{0,3}}?(?:may|can)(?: |$))"
)
_RAW_COMPOUND = re.compile(
    rf"\s*[,;.]\s*(?:(?:and|but|or)\s+)?(?=(?:no\s+)?(?:\w+\s+){{1,4}}?{_MODAL}\b)"
    rf"|\s+(?:and|but)\s+(?=no\s+(?:\w+\s+){{1,4}}?{_MODAL}\b)"
    rf"|\s+but\s+(?=(?:\w+\s+){{0,4}}?(?:may|can)\b)",
    re.IGNORECASE,
)
# "Agents must run the safety checks before deploying", "without first running the safety
# checks": the gateway records that the checks passed on a config, which is the evidence shape
_RUN_CHECKS = re.compile(
    r"\b(?:must|need to|have to|has to) (?:run|complete|execute) safety check before\b"
    r"|\bwithout (?:first )?(?:running|passing|completing) safety check\b"
)
_CHECKS_FORM = (
    "The gateway records that the safety checks passed on the exact config of a call, not that "
    "someone ran them, and it is written as the evidence that lifts a prohibition: 'No <who> "
    "may <action> on <tiers> unless that exact configuration passed the safety checks.'"
)
# a ';' or '.' inside the bullet, then a clause with its own modal (normalizing drops both)
_RAW_STOP = re.compile(rf"\s*[;.]\s+(?=(?:\w+\s+){{0,4}}?{_MODAL}\b)", re.IGNORECASE)
# "No agent may X. This applies during a change freeze.": when the rule holds, said apart from it
_APPLIES = re.compile(
    r"\.\s+(?:this|it|that|the rule|this rule)\s+(?:only\s+)?(?:applies|holds|is in effect)\b",
    re.IGNORECASE,
)
_WHEN_APART = (
    "This bullet says when the rule holds in a sentence of its own, and a second sentence is "
    "never read as a condition of the first. Clausewall checks time only as a declared calendar "
    "window, written in the rule itself: 'During <calendar>, no <who> may <action> on <tiers>.'"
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
_NEITHER = re.compile(rf"neither (?P<a>.+?) nor (?P<b>.+?) {_MODAL} (?P<act>.+)")
_NO_BOTH = re.compile(rf"no (?P<a>\S+) and (?P<b>\S+) {_MODAL} .+")
_MARKER_TAIL = re.compile(r" (?:unless|without|only with|during|,) .*$")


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


# a second half that grants ("but may deploy to staging", "and engineers may"): no negation
_GRANT = re.compile(r"^(?:(?:and|but|or)\s+)?(?:\w+\s+){0,3}?(?:may|can)\b", re.IGNORECASE)
_NEGATION = re.compile(r"\b(?:no|not|never|cannot|\w+n[\u2019']t)\b", re.IGNORECASE)


_RAW_CONDITION = re.compile(
    r"\b(?:unless|without|during|throughout|while|when|whenever|if|until|before|after|only|within"
    r"|duration|as long as|freeze)\b",
    re.IGNORECASE,
)
_WHOLE_RULES = (
    "Write two bullets, each a whole rule with its own place, and with its own condition if it "
    "has one."
)


def _halves(parts: list[str], raw: str, compiles: Compiles) -> str:
    """How to split a compound: the two halves as written, if each is a rule of its own. Not when
    'or' joins them (the second may lift the first) or when only one half states a condition (it
    may hold for both): then no sentence is filled in, since it would lose the condition."""
    said = [_sentence(part) for part in parts]
    conditions = {bool(_RAW_CONDITION.search(part)) for part in parts}
    joined = raw.strip()[len(parts[0]) : len(raw.strip()) - len(parts[-1])]
    whole = len(parts) == 2 and len(conditions) == 1 and all(compiles(rule) for rule in said)
    if not whole or re.search(r"\bor\b", joined, re.IGNORECASE):
        return _WHOLE_RULES
    return f"Split it into two bullets: {' and '.join(repr(rule) for rule in said)}"


def _compound(text: str, raw: str, compiles: Compiles) -> str | None:
    # the first join with a rule before it ("during <calendar>, no ..." has none)
    joins = _COMPOUND.finditer(text)
    match = next((m for m in joins if re.search(rf"\b{_MODAL}\b", text[: m.start()])), None)
    if match is None and _RAW_STOP.search(raw):  # "; engineers may": the ';' is not in ``text``
        match = _RAW_STOP.search(raw)
        text = raw.lower()
    if match is None or not re.search(rf"\b{_MODAL}\b", text[: match.start()]):
        return None
    parts = [p for p in _RAW_COMPOUND.split(raw.strip(), maxsplit=1) if p.strip()]
    ruled = len(parts) == 2 and re.search(rf"\b{_MODAL}\b", parts[0], re.IGNORECASE)
    if ruled and _GRANT.match(parts[1].strip()) and not _NEGATION.search(parts[1]):
        approved = re.search(r"\bapprov|\bsign", parts[1], re.IGNORECASE)
        approve = (
            " If an approval is meant to lift the rule, write one rule: 'No <who> may <action> on "
            "<tiers> without approval from <N> different engineers, neither of whom is the "
            "requester, given within the last <N> <unit>.'"
            if approved
            else ""
        )
        rule = _sentence(parts[0])  # not shown if the rest may be what lifts it
        kept = f" ('{rule}')" if compiles(rule) and not approved else ""
        return (
            f"This bullet states a rule and then a permission ('{parts[1].strip().rstrip('.')}'). "
            "A rule can only restrict, and a call no rule restricts is already allowed, so the "
            f"permission has nothing to compile: keep the rule{kept} and "
            f"delete the rest, or narrow the rule itself if it says too much.{approve}"
        )
    return (
        "This bullet states two rules, but one bullet compiles to one rule. "
        f"{_halves(parts, raw, compiles)}"
    )


def _passive(text: str, principals: Mapping[str, str], suggest: Suggest) -> str | None:
    head = _MARKER_TAIL.sub("", text)
    tail = text[len(head) :]
    generic = any_ban(text)
    match = _PASSIVE.fullmatch(head)
    if match is None or match["obj"] in principals:
        return None
    rest = match["rest"]
    by = re.search(r" by (?P<who>.+?)(?= on | to | in | against |$)", rest)
    if by is None and (match["neg"] or not match["not"]):
        return None  # "No configuration may be deployed ...": binds anyone, and reads as such
    if not match["neg"] and not match["not"] and " only with " in text:
        return (
            "This sentence is a passive permission with a condition, and the grammar reads it "
            "only actively, naming who it restricts: 'An agent may <action> on <tiers> only "
            "with an elevation granted to it less than <N> <unit> ago in its current session.'"
        )
    if bool(match["neg"]) == bool(match["not"]):
        # "Production databases may be dropped by agents" grants; "no X may not be" negates
        # twice. Never offered as the prohibition: that would be the reverse of what was written.
        return (
            "This sentence is passive and does not forbid anything: it grants a permission (or "
            "negates twice), and Clausewall compiles only restrictions. If a restriction is "
            f"meant, write it actively as one: {generic}"
        )
    if by is not None and by["who"] not in principals:
        known = ", ".join(sorted(set(principals.values()) - {"anyone"}))
        return (
            f"This sentence is passive, and '{by['who']}' is not a principal I know ({known}). "
            f"Write it actively, naming one of them: {generic}"
        )
    who = by["who"] if by else "one"
    rest = rest[: by.start()] + rest[by.end() :] if by else rest
    rule = suggest(who, f"{match['verb']} {match['obj']}{rest}{tail}")
    named = "It names no one, so it would bind anyone. " if by is None else ""
    return (
        f"This sentence is passive, and '{match['verb']}' with the words around it is not an "
        "action the vocabulary has, so what it forbids is not known. "
        f"{named}Write it actively, with an action the catalog has: {_fix(rule, generic)}"
    )


def misshapen(
    text: str, raw: str, principals: Mapping[str, str], suggest: Suggest, compiles: Compiles
) -> str | None:
    """Why the normalized sentence ``text`` (written ``raw``) has a refused shape, with a fix;
    ``None`` if it has none of them."""
    if _APPLIES.search(raw):
        return _WHEN_APART
    if _RUN_CHECKS.search(text):
        return _CHECKS_FORM
    if found := _compound(text, raw, compiles):
        return found
    if let := _LET.fullmatch(text):
        split = _split_principal(let["rest"].split(), principals)
        rule = suggest(*split) if split else None
        return (
            "'Never let ...' is an instruction to a person, not a rule about a call. Write the "
            f"prohibition itself: {_fix(rule, any_ban(text))}"
        )
    if forbidden := _FORBIDDEN_FOR.fullmatch(text):
        rule = suggest(forbidden["who"], forbidden["act"])
        return (
            "'It is forbidden for <who> to ...' is not a shape the grammar reads. Make the one "
            f"restricted the subject: {_fix(rule, any_ban(text))}"
        )
    if _EXEMPTION.search(text):
        return (
            "'does not require approval' states an exemption, but a rule can only add a "
            "restriction: a call no rule restricts is already allowed. Delete this bullet; if "
            "another rule holds these calls, narrow that rule instead."
        )
    if pair := _pair(text, suggest):
        return pair
    if ONLY_CONDITION.match(text):  # refused for its 'only', whoever the passive names
        return _second_sentence(raw)
    return _passive(text, principals, suggest) or _second_sentence(raw)


def _pair(text: str, suggest: Suggest) -> str | None:
    """'Neither A nor B may', 'No A and B may' and 'Not even A may': whom it binds is asked."""
    if neither := _NEITHER.fullmatch(text):
        rules = [
            _fix(suggest(neither[w], neither["act"]), f"'No {neither[w]} may ...'") for w in "ab"
        ]
        return (
            f"'Neither {neither['a']}s nor {neither['b']}s may ...' names two principals, but one "
            f"rule restricts one principal. Write two bullets: {rules[0]} and {rules[1]}."
        )
    if both := _NO_BOTH.fullmatch(text):
        return (
            f"'No {both['a']} and {both['b']} may ...' can forbid it to each of them, or only to "
            "the two together, and which is meant is never guessed. If each is forbidden, join "
            f"them with 'or': 'No {both['a']} or {both['b']} may ...'."
        )
    if even := _NOT_EVEN.fullmatch(text):
        everyone = suggest("one", even["act"])
        only = suggest(even["who"], even["act"])
        also = f" (or {_fix(only, '')} if only {even['who']}s are meant)" if only else ""
        return (
            f"'Not even {even['who']}s may ...' implies the rule binds everyone, and that is "
            f"never guessed. Say who it binds: "
            f"{_fix(everyone, any_ban(text).rstrip('.'))}{also}."
        )
    return None


# "No agent may drop a table. Truncate is fine.": a note written in the bullet, after the rule
_SENTENCE_END = re.compile(r"[.!?]\s+(?=[A-Za-z(\"'])")
# a sentence that goes on with the rule's own condition ("... Unless two engineers approved
# it ..."), as an indented paragraph of the bullet may: read as part of the rule, as written
_CONTINUES = re.compile(r"(?:unless|without|only with|during)\b", re.IGNORECASE)


def _second_sentence(raw: str) -> str | None:
    """A bullet with a sentence after the rule: a note, never read as part of the rule."""
    stop = _SENTENCE_END.search(raw.strip())
    if stop is None:
        return None
    rest = raw.strip()[stop.end() :].strip()
    if _CONTINUES.match(rest) and _SENTENCE_END.search(rest) is None:
        return None
    return (
        f"This bullet holds more than one sentence ('{rest}'), but a bullet is one rule "
        "sentence: every word after the rule would be read as part of it, and a note is never "
        "told apart from a condition. Keep the rule alone in the bullet, and move the note out "
        "of it (a paragraph after the list, or an HTML comment on its own line)."
    )


# "<who> may only <action> with an elevation ...": 'only' may limit more than the condition
MAY_ONLY_WITH_ELEVATION = re.compile(r"(?!no )\S.*? may only .+ with elevation\b")
# "may only deploy to production with an elevation ...": the rewrite the refusal offers
_RAW_ONLY_WITH = re.compile(
    r"\bmay\s+only\s+(?P<act>.+?)\s+with\s+(?P<el>(?:an?\s+)?elevation\b)", re.IGNORECASE
)


def only_elevation(raw: str) -> str:
    """'<who> may only <action> with an elevation ...' is refused: 'only' may limit the action
    or the place ("only to production": never on staging) as well as the condition, and which
    is meant is never guessed. The refusal offers the elevation shape with 'only' moved."""
    moved = ""
    if said := _RAW_ONLY_WITH.search(raw):
        rule = f"{raw[: said.start()]}may {said['act']} only with {said['el']}{raw[said.end() :]}"
        moved = f" If the elevation is all that is meant, write: '{rule.strip()}'"
    return (
        "'may only <action> ... with an elevation' can mean that the action needs an elevation, "
        "or also that it is allowed nowhere and in no other way (only this action, only on "
        "these tiers), and which is meant is never guessed. The elevation shape puts 'only' "
        "before its condition: 'An agent may <action> on <tiers> only with an elevation granted "
        f"to it less than <N> <unit> ago in its current session.'{moved} If the action must "
        "also be forbidden elsewhere, add that as its own prohibition."
    )


_WHEN = r"(?:if|when|whenever|after|once)"
_MAY = r"(?:may|can|must|shall|(?:is|are) (?:allowed|permitted)(?: to)?)"
_MAY_ONLY = rf"(?:{_MAY} only|(?:is|are) only (?:allowed|permitted)(?: to)?)"
# "<who> may only <action> if <condition>", "<who> may <action> only if <condition>" and "only if
# <condition> may <who> <action>", on the normalized sentence
ONLY_CONDITION = re.compile(
    rf"(?!no |only (?!{_WHEN} ))(?:\S.*? {_MAY_ONLY} (?:.+? )??{_WHEN}"
    rf"|\S.*? {_MAY} (?!not |never )(?:.+? )??only {_WHEN}"
    rf"|only {_WHEN}(?= .+ {_MAY} )) (?P<cond>.+)"
)
# the same condition on a prohibition: "No agent may X only if Y", "Agents must not X only if Y"
NEGATED_ONLY_CONDITION = re.compile(
    rf"(?:no .+? {_MAY}|.+? (?:{_MAY} (?:not|never)|cannot)) (?:only .+?|.+? only) {_WHEN} "
)
# the two active forms as written, for the prohibition the refusal offers
_RAW_ONLY_WHEN = re.compile(
    rf"(?P<who>\S.*?) (?:{_MAY_ONLY}|{_MAY}(?= .+\bonly {_WHEN} ))(?: only)? (?P<act>.+?)"
    rf",?(?: but)?(?: if and)?(?: only)? {_WHEN} (?P<cond>.+)",
    re.IGNORECASE,
)


def only_condition(raw: str, compiles: Compiles) -> str:
    """'<who> may only <action> if <condition>' is refused as ``only_elevation`` is. The refusal
    offers the prohibition the condition lifts, filled in only if it ``compiles``."""
    moved = ""
    if said := _RAW_ONLY_WHEN.fullmatch(" ".join(raw.split())):
        rule = f"{said['who']} must not {said['act']} unless {said['cond']}"
        if compiles(rule):
            moved = f" If the condition is all that is meant, write: '{rule}'"
    return (
        "'may only <action> ... if <condition>' (or 'only if', 'only when', 'only after', 'only "
        "once') can mean that the action is denied unless the condition holds, or also that it "
        "is allowed nowhere and in no other way (only this action, only on these tiers), and "
        "which is meant is never guessed. Write the prohibition and what lifts it: 'Agents must "
        f"not <action> on <tiers> unless <condition>.'{moved} If the action must also be "
        "forbidden elsewhere, add that as its own prohibition."
    )
