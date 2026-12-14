"""Offline English → IR parser: a small grammar over a controlled vocabulary. No LLM, no guessing.

A clause is normalized (lowercase words and commas, determiners dropped, lemmas applied; see
``lexicon.py``) and then matched against exactly one rule shape, picked by its marker:

    window       "during <calendar>, no <who> may <action> on <tiers>"   (or "during" at the end)
    approval     "<action> on <tiers> requires approval from <approvers>, ..., within last <age>"
                 "no <who> may <action> on <tiers> without approval from <approvers> ..."
    elevation    "<who> may <action> on <tiers> only with an elevation ... <age> ... <session>"
                 "no <who> may <action> on <tiers> without an elevation ... <age> ... <session>"
    evidence     "no <who> may <action> [on <tiers>] unless <evidence>"
    prohibition  "no <who> may <action> on <tiers>" with no marker at all; also
                 "<who> must not <action> ...", "<action> ... is forbidden [for <who>]"

The negation of a prohibition may be written "no <who> may|shall" or "<who> may|must|shall
not|never" (and "cannot"); each form gives the same IR. A second negation ("may never not") is
refused, never read as a double negative. A recurring time window ("on Fridays", "after 6pm") is
refused with its own question (``recurring.py``): only calendar windows are supported.
    expiry       "elevations ... expire after <age>": always refused, it never says what is guarded

Each shape cuts the sentence into slot phrases (``phrases.py``), and each phrase must be consumed
completely. Anything vague, unknown, missing or left over becomes a question in a ``Refusal``; a
filled rule must also pass ``validate_rule`` with no problems. A sentence that matches no shape
is told which shape it came closest to and what that shape still needs.
"""

import re
from collections.abc import Mapping

from clausewall.catalog import GRANT_GROUP, Catalog, Inventory
from clausewall.compiler.ambiguity import SHAPES, QuestionList, Refusal, vague_hits
from clausewall.compiler.clauses import Clause
from clausewall.compiler.ir import RULE, AnyRule, Calendar, Source
from clausewall.compiler.lexicon import (
    LEXICON,
    LEXICON_PATH,
    VOCABULARY_NAME,
    Lexicon,
    LexiconError,
    check_lexicon,
    load_lexicon,
    normalize,
)
from clausewall.compiler.phrases import SlotReader, Slots
from clausewall.compiler.recurring import question as recurring_question
from clausewall.compiler.recurring import recurring_windows
from clausewall.compiler.validate import validate_rule

__all__ = [
    "EFFECTS",
    "LEXICON",
    "LEXICON_PATH",
    "REQUIRED",
    "VOCABULARY_NAME",
    "Lexicon",
    "LexiconError",
    "check_lexicon",
    "load_lexicon",
    "normalize",
    "parse_clause",
]

_MARKERS = {
    "window": r"(?:^| )during ",
    "approval": r" (?:require|need) approval(?: |$)",
    "elevation": r" only with ",
    "evidence": r" unless ",
    "without": r" without ",
    "expiry": r" expire after ",
}
_CORES = (  # (pattern, is a prohibition); the first match wins
    (re.compile(r"no (?P<who>.+?) (?:may|shall) (?P<act>.+)"), True),
    (re.compile(r"(?P<who>.+?) (?:may|must|shall) (?:not|never) (?P<act>.+)"), True),
    (re.compile(r"(?P<who>.+?) cannot (?P<act>.+)"), True),
    (re.compile(r"(?P<who>.+?) may (?P<act>.+)"), False),
)
_PASSIVE = re.compile(r"no (?P<obj>.+?) (?:may|shall) be (?P<verb>\S+)(?P<rest>.*)")
_NEGATORS = frozenset({"not", "never", "no"})  # a second one after the core's own negation
_FORBIDDEN = re.compile(
    r"(?P<act>.+?) (?:is|are) (?:forbidden|prohibited|not allowed|not permitted)"
    r"(?: for (?P<who>.+))?"
)
EFFECTS = {
    "window": "deny",
    "approval": "require_approval",
    "elevation": "deny",
    "evidence": "deny",
    "prohibition": "deny",
}
REQUIRED = {
    "window": ("principal", "actions", "resource", "calendar"),
    "approval": ("principal", "actions", "resource", "approvers", "max_age"),
    "elevation": ("principal", "actions", "resource", "max_age", "session_bound"),
    "evidence": ("principal", "actions", "resource", "evidence"),
    "prohibition": ("principal", "actions", "resource"),
}
_CLOSEST = (  # (word in the sentence, shape it is closest to, what that shape still needs)
    ("approv", "approval", "'requires approval from <N> different engineers, neither of whom "
     "is the requester, given within the last <N> <unit>'"),
    ("elevat", "elevation", "'only with an elevation granted to it less than <N> <unit> ago in "
     "its current session'"),
    ("freeze", "window", "'During <calendar>, no <who> may <action> on <tiers>'"),
)  # fmt: skip
_PROHIBITION = "the prohibition shape, '" + SHAPES[4].split(": ", 1)[1].rstrip(".") + "'"

Core = tuple[bool, str, str]  # (is a prohibition, who phrase or "" for anyone, action phrase)


class _Parser:
    def __init__(self, lexicon: Lexicon, catalog: Catalog, questions: QuestionList) -> None:
        self.lex, self.q = lexicon, questions
        self.slots = SlotReader(lexicon, catalog, questions)

    def parse(self, text: str, raw: str) -> tuple[str | None, Slots]:
        found = [kind for kind, marker in _MARKERS.items() if re.search(marker, text)]
        if len(found) > 1:
            self.q.ask(
                "sentence",
                f"This sentence mixes the {' and '.join(found)} shapes, but "
                "one bullet compiles to one rule. Split it into separate bullets.",
            )
            return None, {}
        if not found:
            return self._prohibition_shape(text, raw)
        kind = found[0]
        if kind == "without":
            return self._without(text)
        slots = getattr(self, f"_{kind}")(text)
        return ("elevation" if kind == "expiry" else kind), slots

    # ---- shapes ----

    def _prohibition_shape(self, text: str, raw: str) -> tuple[str | None, Slots]:
        core = self._match_core(text)
        if core is None or not core[0]:
            self.q.ask("sentence", self._closest(text, raw, core))
            return None, {}
        return "prohibition", self._core_slots(core)

    def _window(self, text: str) -> Slots:
        match = re.fullmatch(r"during (?P<cal>.+?) , (?P<core>.+)", text) or re.fullmatch(
            r"(?P<core>.+?) during (?P<cal>.+)", text
        )
        if match is None:
            self.q.ask("sentence", "Write the window as 'During <calendar>, no <who> may ...'.")
            return {}
        cal = self.slots.lookup("calendar", "calendars", match["cal"], "a calendar the gateway has")
        return {**self._prohibition(match["core"], "during"), **cal}

    def _evidence(self, text: str) -> Slots:
        core, evidence = text.split(" unless ", 1)
        ev = self.slots.lookup("evidence", "evidence", evidence, "evidence the gateway records")
        return {**self._prohibition(core, "unless"), **ev}

    def _approval(self, text: str) -> Slots:
        match = re.fullmatch(r"(?P<subject>.+?) (?:require|need) approval(?P<tail>.*)", text)
        assert match is not None  # the marker guarantees it
        slots: Slots = {"principal": "anyone", **self.slots.action_scope(match["subject"])}
        return slots | self.slots.approval_tail(match["tail"])

    def _without(self, text: str) -> tuple[str | None, Slots]:
        """'no <who> may <action> without <approval | elevation> ...': the negative forms."""
        core, condition = text.split(" without ", 1)
        slots = self._prohibition(core, "without")
        if approval := re.fullmatch(r"(?P<pre>.*?)\bapproval\b(?P<tail>.*)", condition):
            self.slots.leftover(approval["pre"], "before 'approval'")
            return "approval", slots | self.slots.approval_tail(approval["tail"])
        if elevation := re.fullmatch(r"elevation\b(?P<tail>.*)", condition):
            tail = re.sub(r"^ granted(?: to (?:it|agent|them))?\b", " ", elevation["tail"])
            return "elevation", slots | self.slots.elevation_tail(tail)
        self.q.ask(
            "sentence",
            f"'without {condition}': only an approval ('without approval from <N> different "
            "engineers ...') or an elevation ('without an elevation granted to it less than "
            f"<N> <unit> ago in its current session') can lift a prohibition, and "
            f"'{condition}' is neither.",
        )
        return None, slots

    def _elevation(self, text: str) -> Slots:
        core, tail = text.split(" only with ", 1)
        match = self._match_core(core)
        slots = self._core_slots(match) if match else {}
        if match is None or match[0]:
            self.q.ask(
                "sentence",
                "'only with' needs a permission: 'An agent may <action> on "
                "<tiers> only with an elevation ...'.",
            )
        head = re.match(r"elevation\b(?: granted(?: to (?:it|agent|them))?\b)?", tail)
        if head is None:
            self.q.ask(
                "sentence", "Only 'only with an elevation ...' is supported after 'only with'."
            )
            return slots
        return slots | self.slots.elevation_tail(tail[head.end() :])

    def _expiry(self, text: str) -> Slots:
        subject, tail = text.split(" expire after ", 1)
        match = re.fullmatch(
            r"(?:elevated permission|elevation)(?: granted to (?P<who>.+))?", subject
        )
        if match is None:
            self.q.ask(
                "sentence", "Only elevations can expire; this sentence does not say what expires."
            )
            return {}
        self.q.ask(
            "actions",
            "Which actions require a fresh elevation? The sentence says when an "
            "elevation expires, not what it is needed for. Reword it as: "
            + SHAPES[2].split(": ", 1)[1],
        )
        who = match["who"]
        slots = self.slots.lookup("principal", "principals", who, "a principal") if who else {}
        return slots | self.slots.elevation_tail(f"expire after {tail}")

    # ---- the core '<who> may <action>' ----

    def _prohibition(self, core: str, marker: str) -> Slots:
        match = self._match_core(core)
        if match is None:
            self.q.ask(
                "sentence", f"Could not find '<who> may ...' or 'no <who> may ...' in '{core}'."
            )
            return {}
        if not match[0]:
            self.q.ask(
                "sentence",
                f"'{marker}' needs a prohibition such as 'no agent may ...'; '{core}' is not one.",
            )
        return self._core_slots(match)

    def _match_core(self, core: str) -> Core | None:
        passive = _PASSIVE.fullmatch(core)
        if passive and passive["obj"] not in self.lex.tables["principals"]:
            return True, "", f"{passive['verb']} {passive['obj']}{passive['rest']}"
        if forbidden := _FORBIDDEN.fullmatch(core):
            return True, forbidden["who"] or "", forbidden["act"]
        for pattern, negative in _CORES:
            if match := pattern.fullmatch(core):
                return negative, match["who"], match["act"]
        return None

    def _core_slots(self, core: Core) -> Slots:
        negative, who, act = core
        first = act.split(" ", 1)[0]
        if negative and first in _NEGATORS:
            self.q.ask(
                "sentence",
                f"'{first}' negates the rule a second time ('may never not ...'), and a double "
                "negative is never guessed at. State it once: 'no <who> may <action> ...'.",
            )
            act = act.partition(" ")[2]  # read the rest, so the other questions are about it
        principal: Slots = {"principal": "anyone"}
        if who:
            principal = self.slots.lookup("principal", "principals", who, "a principal")
        return {**principal, **self.slots.action_scope(act)}

    def _closest(self, text: str, raw: str, core: Core | None) -> str:
        """The generic refusal, made specific where that is cheap to work out."""
        hint = next(  # the first entry of the table that matches, not the leftmost word
            (h.question for h in self.lex.shape_hints if any(vague_hits(raw, (h,)))), ""
        )
        lead = "No supported rule shape matches this sentence."
        if core is not None:  # '<who> may <action>' with no prohibition
            return (
                f"{lead} Closest: {_PROHIBITION}. It grants a permission, but a rule can only "
                f"restrict; say 'no {core[1]} may ...' (or add 'only with an elevation ...'). "
                f"{hint}".strip()
            )
        for word, shape, needs in _CLOSEST:
            if word in text:
                return (
                    f"{lead} Closest: the {shape} shape, which still needs {needs}. {hint}".strip()
                )
        return (
            f"{lead} Closest: {_PROHIBITION}, but no '<who> may' or 'no <who> may' was found. "
            f"{hint}"
        ).strip()


def _hints(lex: Lexicon, catalog: Catalog, inventory: Inventory) -> dict[str, tuple[str, ...]]:
    raw = lex.raw
    actions = (*sorted(g for g in catalog.groups if g != GRANT_GROUP), *sorted(catalog.tools))
    tiers = (*sorted({env.tier for env in inventory.environments}), "any environment")
    return {
        "principal": ("agent", "engineer", "no one"),
        "actions": actions,
        "resource": tiers,
        "resource.tiers": tiers,
        "calendar": tuple(p for ps in raw.get("calendars", {}).values() for p in ps),
        "approvers": ("from <N> different engineers, neither of whom is the requester",),
        "approvers.role": tuple(raw["roles"]),
        "approvers.distinct": ("different engineers",),
        "approvers.exclude_requester": tuple(raw["requester_exclusion"]),
        "max_age": ("seconds", "minutes", "hours"),
        "session_bound": ("in its current session",),
        "evidence": tuple(p for ps in raw["evidence"].values() for p in ps),
        "sentence": SHAPES,
    }


def parse_clause(
    clause: Clause,
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    *,
    lexicon: Lexicon = LEXICON,
) -> AnyRule | Refusal:
    """The clause as a fully filled, validated rule, or a refusal with clarifying questions.

    ``lexicon`` must carry the vocabulary of the policy set ``catalog`` belongs to (``build``
    loads it from the set's ``vocabulary.yaml``); the default is the core alone.
    """
    check_lexicon(lexicon, catalog, inventory)
    questions = QuestionList(_hints(lexicon, catalog, inventory))
    hidden = sorted({c for c in clause.text if c.isalnum() and not c.isascii()})
    if hidden:  # the tokenizer would drop them silently (full-width "or staging")
        questions.ask(
            "sentence",
            "The compiler reads English only, by design, so that no clause is ever half-read. "
            f"The letters {''.join(hidden)!r} are not plain ASCII letters, so this clause is "
            "refused rather than read in part; nothing is transliterated. Write it in English, "
            "in plain ASCII letters and digits.",
        )
    windows, text = recurring_windows(lexicon.norm(clause.text))
    if windows:  # asked before the vague table, so its 'calendar' question is this one
        questions.ask("calendar", recurring_question(windows))
    for slot, question in vague_hits(clause.text, lexicon.vague):
        questions.ask(slot, question)
    parser = _Parser(lexicon, catalog, questions)
    kind, slots = parser.parse(text, clause.text)
    for slot in REQUIRED.get(kind or "", ()):
        if slot not in slots:
            questions.ask(slot)
    source = Source(file=clause.file, line=clause.line, sha256=clause.sha256)
    if questions.questions or kind is None:
        return Refusal(clause.id, source, clause.text, questions.questions)
    rule = RULE.validate_python(
        {
            **slots,
            "kind": kind,
            "effect": EFFECTS[kind],
            "clause_id": clause.id,
            "source": source,
            "parsed_by": "patterns",
            "signoff": {"status": "pending", "back_translation": None},
            "assumed": [],
        }
    )
    for problem in validate_rule(rule, catalog, inventory, calendars):
        questions.ask_problem(problem)
    return (
        Refusal(clause.id, source, clause.text, questions.questions)
        if questions.questions
        else rule
    )
