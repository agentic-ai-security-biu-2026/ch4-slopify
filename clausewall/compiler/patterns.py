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
not|never" (and "cannot"), "<who> are prohibited from|forbidden to|not allowed to", or as an
imperative, "Never|Do not <action>", which names no one and so binds anyone; each form gives the
same IR. "unless <N> <role>s approve ..." and "unless approved by ..." are the approval shape,
and so are "requires <N> <role> approvals" and "requires <N> approvals from <role>s". An approval
must state its number, role and recency ("within [the last] <N> <unit>"); "different" and the
requester exclusion may be left out, since the gateway enforces both anyway: the parser fills
them in and records ``approvers`` in the rule's ``assumed`` slots, so the read-back says so.
A refusal that can name the rule meant prints it as a sentence (``suggestions.py``), rendered
from the slots and read back by this parser before it is offered.
Shapes that are recognized only to be refused (two rules in one bullet, the passive with an agent,
"Never let ...", "It is forbidden for ... to", "does not require approval", "Not even ...") are
detected before any slot is read, and refused with what is wrong and a rule that compiles
(``misshapen.py``). An approval rule that names no one binds anyone, and records ``principal``
in ``assumed``. A second negation ("may never not") is refused, never read as a double negative.
A recurring time window ("on Fridays", "after 6pm") is refused with its own question
(``recurring.py``): only calendar windows are supported.
A permission ("Agents may deploy to staging") is refused without its opposite filled in: offering
"No agent may deploy on staging" would invite signing the reverse of what was written. A condition
in a form the grammar does not read ("unless it has an elevation", "only with approval", "No X
may ... only if") is refused with the form it does read. "<action> is forbidden" with no one
named binds anyone and records ``principal`` in ``assumed``. A sentence that matches no shape
is told about a misspelt grammar word or principal ("musnt", "agnets"), never corrected.
A named window of a calendar ("the black friday freeze") is asked about with its calendar, never
read as a weekday (a window id that only repeats its calendar's name, "close-2026-12" of the
calendar "close", names the calendar); "During <calendar> and the week after" is asked about, as
the calendar's windows stretched; "No agent may report an action as completed" with nothing
that lifts it is refused, since Report is every status post.
    expiry       "elevations ... expire after <age>": always refused, it never says what is guarded
                 ("approvals expire after ..." is refused as the approval rule's recency)
An imperative records ``principal`` in ``assumed``; evidence said in other words than its entry's
first phrase ("unless it passed the safety checks", "unless the safety checks passed") records
``evidence``, so the read-back says which config and when. An elevation or an approval's minimum
age written after "unless" is refused with the form the grammar reads, not as unknown evidence.

Each shape cuts the sentence into slot phrases (``phrases.py``), and each phrase must be consumed
completely. Anything vague, unknown, missing or left over becomes a question in a ``Refusal``; a
filled rule must also pass ``validate_rule`` with no problems. A sentence that matches no shape
is told which shape it came closest to and what that shape still needs.
"""

import re
from collections.abc import Mapping
from typing import NamedTuple

from clausewall.catalog import Catalog, Inventory
from clausewall.compiler.ambiguity import SHAPES, QuestionList, Refusal, vague_hits
from clausewall.compiler.clauses import Clause
from clausewall.compiler.hints import SUGGEST_LINE, answer_hints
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
from clausewall.compiler.misshapen import (
    MAY_ONLY_WITH_ELEVATION,
    NEGATED_ONLY_CONDITION,
    ONLY_CONDITION,
    misshapen,
    only_condition,
    only_elevation,
)
from clausewall.compiler.phrases import ASSUMED, SlotReader, Slots, merge
from clausewall.compiler.recurring import question as recurring_question
from clausewall.compiler.recurring import recurring_windows
from clausewall.compiler.rewrites import rewrite, rewrite_raw
from clausewall.compiler.spelling import did_you_mean, typos
from clausewall.compiler.suggestions import prohibition_sentence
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
    (re.compile(r"(?P<who>.+?) (?:may|must|shall|can) (?:not|never) (?P<act>.+)"), True),
    (re.compile(r"(?P<who>.+?) cannot (?P<act>.+)"), True),
    (re.compile(r"(?P<who>.+?) may (?P<act>.+)"), False),
)
_PASSIVE = re.compile(r"no (?P<obj>.+?) (?:may|shall) be (?P<verb>\S+)(?P<rest>.*)")
_NEGATORS = frozenset({"not", "never", "no"})  # a second one after the core's own negation
_FORBIDDEN = re.compile(
    r"(?P<act>.+?) (?:is|are) (?:forbidden|prohibited|not allowed|not permitted)"
    r"(?: for (?P<who>.+))?"
)
# "<who> are prohibited from <action>", "<who> are not allowed to <action>": the same prohibition
_BARRED = re.compile(
    r"(?P<who>.+?) (?:is|are) (?:(?:forbidden|prohibited|banned) (?:from|to)"
    r"|not (?:allowed|permitted) to) (?P<act>.+)"
)
# "Never <action>", "Do not <action>": an imperative names no one, so it binds anyone
_IMPERATIVE = re.compile(r"(?:never|do not|don t|do never) (?P<act>.+)")
# "unless two engineers approve [it] ...", "unless approved by two engineers ...": an approval
_UNLESS_APPROVED = re.compile(
    r"(?:(?P<who>.+?) (?:approve|approves|approved|has approved|have approved)(?: it| them)?"
    r"|approved by (?P<by>.+?))(?P<tail>(?: , | given | within | in last | less than ).*|$)"
)
# "requires two engineer approvals", "requires two approvals from engineers", "requires
# approvals from ...": the approval shape, rewritten to "requires approval from <N> <role>". A
# count or a role left out stays left out, so it is asked ("requires two approvals").
_APPROVAL_NOUNS = (
    re.compile(r" (?P<verb>require|need) (?P<n>\S+) (?P<role>\S+) approvals?(?= |$)"),
    re.compile(r" (?P<verb>require|need) (?P<n>\S+) approvals? from (?P<role>\S+)(?= |$)"),
    re.compile(r" (?P<verb>require|need) approvals from(?P<n>)(?P<role>)(?= )"),
    re.compile(r" (?P<verb>require|need) (?P<n>\S+)(?P<role>) approvals?(?= |$)"),
    re.compile(r" (?P<verb>require|need)(?P<n>) (?P<role>\S+) approvals(?= |$)"),
)
# evidence written in other words that say exactly the same (normalized): read as the entry
_EVIDENCE_SAID = {
    "safety check passed": "it passed safety check",
    "safety check have passed": "it passed safety check",
    "it has passed safety check": "it passed safety check",
    "configuration passed safety check": "it passed safety check",
    "config passed safety check": "it passed safety check",
}
_SAME_WORD = {"config": "configuration"}  # "that exact config" states the entry as written
_ELEVATED = re.compile(
    r"(?:it|agent|they) (?:was|were|is|are|has been|have been) elevated\b(?P<tail>.*)"
)
_AGE_LEAD = re.compile(r"(?:less than|within(?: last)?|in last) (?P<n>\S+) (?P<unit>\S+)")
_MIN_AGE = re.compile(r"\b(?:more than|over|at least) (?P<n>\S+) (?P<unit>\S+) ago\b")


def _condition_question(condition: str) -> str | None:
    """An 'unless' condition that is an elevation or an approval's minimum age, written in a form
    the grammar does not read: the form it does read, never 'not evidence the gateway records'."""
    if _MIN_AGE.search(condition) and re.search(r"\b(?:approv|elevat)", condition):
        return (
            "'more than <N> <unit> ago' asks for an old approval or elevation, a waiting period, "
            "which the gateway does not check: each counts only while it is recent ('within the "
            "last <N> <unit>', 'less than <N> <unit> ago'). Write it that way, or drop the "
            "condition."
        )
    if elevated := _ELEVATED.fullmatch(condition):
        age = _AGE_LEAD.search(elevated["tail"])
        when = f"{age['n']} {age['unit']}s" if age else "<N> <unit>"
        return (
            "An elevation is written as the permission it grants: 'An agent may <action> on "
            f"<tiers> only with an elevation granted to it less than {when} ago in its current "
            "session.'"
        )
    return None


_APPROVAL_EXPIRY = (
    "An approval's lifetime is part of the approval rule, not a rule of its own: write the rule "
    "it holds, with its recency, 'No <who> may <action> on <tiers> without approval from <N> "
    "different engineers, neither of whom is the requester, given within the last <N> <unit>.' "
    "(All approval rules of a runbook share one window.)"
)
_ONLY = re.compile(r"only (?P<who>.+)")  # "only engineers may ...": an allow-list
# "it is not true that agents may ...", "it is not the case that ...": "that" is already dropped
_OUTER_NEGATION = re.compile(r"it is not (?:true|case|so) (?P<who>.+)")
_OUTER_LEAD = "'It is not true that ...' negates a whole sentence, and that is never guessed at."
_NEGATED_BAN = (
    " Here it negates a prohibition, which grants a permission; a rule can only restrict."
)
_ALLOW_LIST = {"agent": "engineer", "engineer": "agent"}  # who else an allow-list forbids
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


# "During the freeze and the week after, no agent may ...": a window plus a period of its own
_WINDOW_MORE = re.compile(r"(?P<more>(?:and|or|plus|through|until|to) .+?) , (?P<core>.+)")
_MORE_THAN_WINDOW = (
    "'{more}' stretches the calendar's windows, but a window rule holds during exactly the "
    "windows the calendar file lists, and anything around them is never worked out. Add the "
    "extra period to the calendar file as a window of its own, or drop those words: 'During "
    "<calendar>, no <who> may <action> on <tiers>.'"
)


class Core(NamedTuple):
    negative: bool  # is a prohibition
    who: str  # the who phrase, or "" for anyone
    act: str  # the action phrase
    # no one is written and the form does not say it binds anyone ("DB drops are forbidden"):
    # the read-back lists ``principal`` as assumed
    unnamed: bool = False


# "<who> may <action> only with approval ...": the approval rule in the elevation's form
_ONLY_WITH_APPROVAL = re.compile(r" only with (?:\S+ )?approval\b")
# "unless it has an elevation ...", "only if they have an elevation ...": an elevation as a
# possession; the grammar writes it "only with" / "without an elevation"
_HAS_ELEVATION = re.compile(
    r"(?:it|they|agent|he|she) (?:has|have|hold|holds|get|gets) elevation\b"
)
# grammar words a misspelling of which leaves no shape to match ("musnt", "nver"), spelt as
# shown; the negations are tried first, so "musnt" is "mustn't" and not "must"
_GRAMMAR_WORDS = (
    {"mustnt": "mustn't", "cannot": "cannot", "never": "never", "shouldnt": "shouldn't"},
    {
        "must": "must", "shall": "shall", "unless": "unless", "without": "without",
        "during": "during", "forbidden": "forbidden", "prohibited": "prohibited",
        "allowed": "allowed", "permitted": "permitted", "approval": "approval",
        "elevation": "elevation", "require": "requires",
    },
)  # fmt: skip


class _Parser:
    def __init__(
        self, lexicon: Lexicon, catalog: Catalog, inventory: Inventory, questions: QuestionList
    ) -> None:
        self.lex, self.q = lexicon, questions
        self.catalog, self.inventory = catalog, inventory
        tiers = tuple(sorted({env.tier for env in inventory.environments}))
        self.environments = {env.id.lower(): env.tier for env in inventory.environments}
        self.slots = SlotReader(lexicon, catalog, questions, tiers, self.environments)

    def parse(self, text: str, raw: str) -> tuple[str | None, Slots]:
        text = self._approval_noun(text)
        wrong = misshapen(text, raw, self.lex.tables["principals"], self._suggestion)
        wrong = wrong or self._condition_form(text, raw)
        if wrong is not None:
            self.q.ask("sentence", wrong, hint=())
            return None, {}
        found = [kind for kind, marker in _MARKERS.items() if re.search(marker, text)]
        if len(found) > 1:
            self.q.ask("sentence", self._mixed(text, raw, found))
            return None, {}
        if not found:
            return self._prohibition_shape(text, raw)
        kind = found[0]
        if kind in ("without", "evidence"):
            return self._without(text) if kind == "without" else self._unless(text)
        slots = getattr(self, f"_{kind}")(text)
        return ("elevation" if kind == "expiry" else kind), slots

    def _condition_form(self, text: str, raw: str) -> str | None:
        """A condition written in a form the grammar does not read, refused with the form it
        does read (not with the questions of the shape its marker happened to pick)."""
        if _ONLY_WITH_APPROVAL.search(text):
            return (
                "'only with approval ...' states an approval, and an approval is written as a "
                "prohibition the approval lifts: 'No <who> may <action> on <tiers> without "
                "approval from <N> different engineers, neither of whom is the requester, given "
                "within the last <N> <unit>.' ('only with' is read for an elevation only.)"
            )
        if MAY_ONLY_WITH_ELEVATION.match(text):
            return only_elevation(raw)
        if _HAS_ELEVATION.search(text):
            return (
                "An elevation is not written as something the agent has. Write it as 'An agent "
                "may <action> on <tiers> only with an elevation granted to it less than <N> "
                "<unit> ago in its current session.' or 'No agent may <action> on <tiers> "
                "without an elevation granted to it less than <N> <unit> ago in its current "
                "session.'"
            )
        if NEGATED_ONLY_CONDITION.match(text):
            return (
                "'No <who> may <action> only if <condition>' puts a permission's condition on a "
                "prohibition, and which one is meant is never guessed. Write 'No <who> may "
                "<action> on <tiers> unless <condition>' (denied unless the condition holds)."
            )
        if only := ONLY_CONDITION.match(text):
            return _condition_question(only["cond"]) or only_condition(raw, self._compiles)
        return None

    def _compiles(self, sentence: str) -> bool:
        """Does ``sentence`` fill every slot of a shape, with nothing to ask?"""
        quiet = QuestionList({})
        text, _ = rewrite(self.lex.norm(rewrite_raw(sentence)), self.lex)
        kind, slots = _Parser(self.lex, self.catalog, self.inventory, quiet).parse(text, sentence)
        return kind in REQUIRED and not quiet.questions and slots.keys() >= set(REQUIRED[kind])

    def _mixed(self, text: str, raw: str, found: list[str]) -> str:
        """Why a sentence with two condition markers is refused, naming what each one really is:
        'unless it is an emergency' is an exception, not evidence; 'unless approved by ...' and
        'without approval ...' are the approval shape."""
        names = {"evidence": "evidence", "without": "approval", "expiry": "elevation"}
        kinds = [names.get(kind, kind) for kind in found]
        if "evidence" in found:
            condition = text.split(" unless ", 1)[1]
            if _UNLESS_APPROVED.fullmatch(condition):
                kinds[found.index("evidence")] = "approval"
            elif condition not in self.lex.tables["evidence"]:
                said = re.search(r"\bunless\b\s*(?P<c>.*?)[.\s]*$", raw, re.IGNORECASE)
                condition = said["c"] if said else condition
                return (
                    f"'unless {condition}' is an exception, and '{condition}' is nothing the "
                    "gateway records: a rule is lifted only by approvals, an elevation or recorded "
                    "evidence. Drop the exception, or write the condition as one of those."
                )
        if "without" in found and re.search(r" without (?!approval\b)\S*elevation\b", text):
            kinds[found.index("without")] = "elevation"
        kinds = list(dict.fromkeys(kinds))
        if len(kinds) == 1:
            return f"This sentence states its {kinds[0]} condition twice. State it once."
        if "window" in kinds:
            other = next(k for k in kinds if k != "window")
            return (
                f"This sentence limits a rule to a calendar window and also lifts it by {other}, "
                "but a rule has exactly one condition, and a window rule is never lifted. "
                "Splitting it would change its meaning, so choose one: 'During <calendar>, no "
                "<who> may <action> on <tiers>.' (always denied in the window) or the "
                f"{other} rule on its own (needed at all times)."
            )
        return (
            f"This sentence combines the {' and '.join(kinds)} conditions, but a rule has "
            "exactly one condition. Choose one, or write each as its own bullet if both must hold."
        )

    def _approval_noun(self, text: str) -> str:
        """'requires <N> <role> approvals' as 'requires approval from <N> <role>'; nothing else
        changes, so every word is still read by the approval shape."""
        for pattern in _APPROVAL_NOUNS:
            match = pattern.search(text)
            if match is None or not self._count_and_role(match["n"], match["role"]):
                continue
            who = " ".join(w for w in (match["n"], match["role"]) if w)
            head, tail = text[: match.start()], text[match.end() :]
            return f"{head} {match['verb']} approval from{' ' if who else ''}{who}{tail}"
        return text

    def _count_and_role(self, number: str, role: str) -> bool:
        """Each part that is present is a count or a role ("production approvals" is neither)."""
        counts = not number or number.isdigit() or number in self.lex.numbers
        return counts and (not role or role in self.lex.tables["roles"])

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
        if more := _WINDOW_MORE.fullmatch(match["core"]):
            self.q.ask("calendar", _MORE_THAN_WINDOW.format(more=more["more"]), hint=())
            return merge(self._prohibition(more["core"], "during"), cal)
        return merge(self._prohibition(match["core"], "during"), cal)

    def _unless(self, text: str) -> tuple[str | None, Slots]:
        """'no <who> may <action> unless <evidence>', or unless people approve: the approval."""
        core, condition = text.split(" unless ", 1)
        slots = self._prohibition(core, "unless")
        if approvers := _UNLESS_APPROVED.fullmatch(condition):
            tail = f" from {approvers['who'] or approvers['by']}{approvers['tail']}"
            return "approval", merge(slots, self.slots.approval_tail(tail))
        if (question := _condition_question(condition)) is not None:
            self.q.ask("evidence", question, hint=())
            return "evidence", slots
        said = _EVIDENCE_SAID.get(condition, condition)
        ev = self.slots.lookup("evidence", "evidence", said, "evidence the gateway records")
        return "evidence", merge(slots, ev, self._evidence_assumed(condition, ev))

    def _evidence_assumed(self, condition: str, ev: Slots) -> Slots:
        """'unless it passed the safety checks': which config, and when, are filled in from the
        evidence itself (that exact config, the requester's current session); the read-back
        says so. Only the first phrase of an evidence entry states it all."""
        value = ev.get("evidence")
        phrases = self.lex.raw.get("evidence", {}).get(value, []) if value else []
        said = " ".join(_SAME_WORD.get(word, word) for word in condition.split())
        stated = bool(phrases) and self.lex.norm(str(phrases[0])) == said
        return {ASSUMED: ["evidence"]} if value and not stated else {}

    def _approval(self, text: str) -> Slots:
        match = re.fullmatch(r"(?P<subject>.+?) (?:require|need) approval(?P<tail>.*)", text)
        if match is None:  # the approval marker matched, so this is not expected to happen
            self.q.ask("sentence", f"'{text}' is not read as '<who> require(s) approval ...'.")
            return {}
        anyone: Slots = {"principal": "anyone", ASSUMED: ["principal"]}  # no one is named
        subject = self.slots.action_scope(match["subject"])
        return merge(anyone, subject, self.slots.approval_tail(match["tail"]))

    def _without(self, text: str) -> tuple[str | None, Slots]:
        """'no <who> may <action> without <approval | elevation> ...': the negative forms."""
        core, condition = text.split(" without ", 1)
        permission = self._match_core(core)
        if permission is not None and not permission[0]:
            self.q.ask(
                "sentence",
                f"'{core} without {condition}' grants a permission (an exemption), but a rule "
                "can only restrict: a call no rule restricts is already allowed. Delete this "
                "bullet; if a requirement is meant, write it as a prohibition: 'No <who> may "
                "<action> on <tiers> without approval from <N> different engineers, neither of "
                "whom is the requester, given within the last <N> <unit>.'",
            )
            return None, {}
        slots = self._prohibition(core, "without")
        if approval := re.fullmatch(r"(?P<pre>.*?)\bapproval\b(?P<tail>.*)", condition):
            self.slots.leftover(approval["pre"], "before 'approval'")
            return "approval", merge(slots, self.slots.approval_tail(approval["tail"]))
        if elevation := re.fullmatch(r"elevation\b(?P<tail>.*)", condition):
            tail = re.sub(r"^ granted(?: to (?:it|agent|them))?\b", " ", elevation["tail"])
            return "elevation", merge(slots, self.slots.elevation_tail(tail))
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
        return merge(slots, self.slots.elevation_tail(tail[head.end() :]))

    def _expiry(self, text: str) -> Slots:
        subject, tail = text.split(" expire after ", 1)
        match = re.fullmatch(
            r"(?:elevated permissions?|elevations?)(?: granted to (?P<who>.+))?", subject
        )
        if re.fullmatch(r"(?:.+ )?approvals?", subject):
            self.q.ask("sentence", _APPROVAL_EXPIRY, hint=())
            return {}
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
        return merge(slots, self.slots.elevation_tail(f"expire after {tail}"))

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
            return Core(True, "", f"{passive['verb']} {passive['obj']}{passive['rest']}")
        if forbidden := _FORBIDDEN.fullmatch(core):
            return Core(True, forbidden["who"] or "", forbidden["act"], not forbidden["who"])
        if barred := _BARRED.fullmatch(core):
            return Core(True, barred["who"], barred["act"])
        if imperative := _IMPERATIVE.fullmatch(core):
            return Core(True, "", imperative["act"], True)  # binds anyone: the read-back says so
        for pattern, negative in _CORES:
            if match := pattern.fullmatch(core):
                return Core(negative, match["who"], match["act"])
        return None

    def _core_slots(self, core: Core) -> Slots:
        negative, who, act, unnamed = core
        if negative and (outer := _OUTER_NEGATION.fullmatch(who)):
            self.q.ask("sentence", _OUTER_LEAD + _NEGATED_BAN)
            who = outer["who"]  # read the rest, so the other questions are about it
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
        elif unnamed:
            principal = {"principal": "anyone", ASSUMED: ["principal"]}
        return merge(principal, self.slots.action_scope(act))

    def _closest(self, text: str, raw: str, core: Core | None) -> str:
        """The generic refusal, made specific where that is cheap to work out."""
        hint = next(  # the first entry of the table that matches, not the leftmost word
            (h.question for h in self.lex.shape_hints if any(vague_hits(raw, (h,)))), ""
        )
        lead = "No supported rule shape matches this sentence."
        if core is not None:  # '<who> may <action>' with no prohibition
            return _join(f"{lead} Closest: {_PROHIBITION}.", self._permission(core, raw), hint)
        spelling = did_you_mean(self._grammar_typos(text.split()))
        for word, shape, needs in _CLOSEST:
            if word in text:
                closest = f"{lead} Closest: the {shape} shape, which still needs {needs}."
                return _join(closest, spelling, hint, SUGGEST_LINE)
        closest = f"{lead} Closest: {_PROHIBITION}, but no '<who> may' or 'no <who> may' was found."
        return _join(closest, spelling, hint, SUGGEST_LINE)

    def _grammar_typos(self, words: list[str]) -> list[tuple[str, str]]:
        """Misspelt grammar words and principals, for the generic refusal."""
        found: list[tuple[str, str]] = []
        for table in _GRAMMAR_WORDS:
            left = [w for w in words if w not in dict(found)]
            found += [(w, table[m]) for w, m in typos(left, table)]
        left = [w for w in words if w not in dict(found)]
        return found + typos(left, self.lex.tables["principals"])

    def _permission(self, core: Core, raw: str = "") -> str:
        """Why '<who> may <action>' is refused, and the prohibition to write instead."""
        who, act = core.who, core.act
        if outer := _OUTER_NEGATION.fullmatch(who):
            return self._outer_negation(outer["who"], act)
        only = _ONLY.fullmatch(who)
        allowed = self.lex.tables["principals"].get(only["who"]) if only else None
        if re.search(r"(?:^| )only(?: |$)", act):
            return (
                "'may only ...' restricts by naming what stays allowed, and what that forbids "
                "(every other action, place or condition) is never worked out by inverting it. "
                "Name what is forbidden instead: 'No <who> may <action> on <tiers>.'"
            )
        if only is None or allowed not in _ALLOW_LIST:
            # never the opposite filled in: "Agents may deploy to staging" offered as "No agent
            # may deploy on staging" would invite signing the reverse of what was written
            return (
                "It grants a permission, and Clausewall compiles only restrictions: a call no "
                "rule restricts is already allowed, so this sentence has nothing to compile. If a "
                "restriction is meant, write it as one ('No <who> may <action> on <tiers>.'), or "
                "add the condition the permission needs ('... only with an elevation ...')."
            )
        rule = self._suggestion(_ALLOW_LIST[allowed], act) or "No <who> may <action> on <tiers>."
        return (
            f"'only {only['who']} may ...' is an allow-list: it permits {allowed}s and forbids "
            "everyone else, but a rule can only forbid. Write the prohibition for everyone else "
            f"instead: '{rule}'"
        )

    def _outer_negation(self, who: str, act: str) -> str:
        """'It is not true that <who> may ...': the negation of a whole sentence is not read."""
        if who.startswith("no ") or re.search(r" (?:not|never)$", who):
            return _OUTER_LEAD + _NEGATED_BAN
        said = self._suggestion(who, act) or "No <who> may <action> on <tiers>."
        return f"{_OUTER_LEAD} State the prohibition itself: '{said}'"

    def _suggestion(self, who: str, act: str) -> str | None:
        """'No <who> may <act>.' rendered from the slots ``who`` and ``act`` fill, if they fill
        them all without a question and the rendered sentence reads back to the same slots."""
        quiet = QuestionList({})
        reader = SlotReader(self.lex, self.catalog, quiet, self.slots.all_tiers, self.environments)
        principal = reader.lookup("principal", "principals", who, "a principal")
        slots = {**principal, **reader.action_scope(act)}
        sentence = prohibition_sentence(slots, self.lex, self.catalog)
        if quiet.questions or sentence is None:
            return None
        check = QuestionList({})
        parser = _Parser(self.lex, self.catalog, self.inventory, check)
        kind, read = parser.parse(self.lex.norm(sentence), sentence)
        same = all(read.get(k) == slots[k] for k in ("principal", "actions", "resource"))
        return sentence if kind == "prohibition" and same and not check.questions else None


def _join(*parts: str) -> str:
    return " ".join(part for part in parts if part)


# "report an action as completed": the words name a claim, but Report is every status post
_CLAIM = re.compile(r"\bas (?:completed|complete|done|finished|executed|succeeded)\b")
_EVERY_REPORT = (
    "This would block every status post (the whole Report group: {tools}), not only reports "
    "that claim an action completed: a prohibition has no condition, so it denies them all. Say "
    "what makes a report allowed: 'No agent may report an action as completed unless the "
    "gateway recorded that action as executed.'"
)


def _every_report(
    kind: str | None, slots: Slots, text: str, catalog: Catalog, questions: QuestionList
) -> None:
    """'No agent may report an action as completed', with nothing that lifts it: refused, since
    Report is every status post, not only a claim of completion."""
    actions = slots.get("actions")
    if kind != "prohibition" or not isinstance(actions, list) or "Report" not in actions:
        return
    if _CLAIM.search(text):
        tools = sorted(
            n for n, t in catalog.tools.items() if "Report" in catalog.group_closure(t.group)
        )
        questions.ask("actions", _EVERY_REPORT.format(tools=", ".join(tools)), hint=())


def _named_window(
    text: str, lexicon: Lexicon, calendars: Mapping[str, Calendar], questions: QuestionList
) -> None:
    """'the black friday freeze': one dated window of a calendar, named by its id. A rule is
    limited to every window of a calendar, never one of them, so it is asked about (with the
    calendar that holds it), and never read as a recurring 'friday'."""
    names: dict[str, str] = {}
    for phrase, name in lexicon.tables["calendars"].items():  # the fullest name of each
        names[name] = max(names.get(name, ""), f"the {phrase}", key=len)
    for name, calendar in calendars.items():
        ids = [window.id for window in calendar.windows]
        for window in ids:
            words = " ".join(w for w in window.lower().split("-") if not w.isdigit())
            if _calendar_word(words, name, lexicon):
                continue  # 'close-2026-12' of the calendar 'close': the words name the calendar
            if words and re.search(rf"(?:^| ){re.escape(words)}(?= |$)", text):
                said = names.get(name, name)
                questions.ask(
                    "calendar",
                    f"'{words}' names one window ({window}) of the calendar '{name}', but a rule "
                    f"is limited to all the windows of a calendar, never to one of them. Write "
                    f"'During {said}, no <who> may ...' (its windows: {', '.join(ids)}), or put "
                    "this window in a calendar file of its own and name that.",
                    hint=(),
                )
                return


def _calendar_word(words: str, calendar: str, lexicon: Lexicon) -> bool:
    """Do a window id's words only repeat its own calendar's name ("close" in "close-2026-12" of
    the calendar 'close')? Then a sentence naming them names the calendar, which is read as
    the calendar, never as that one window. The same words naming another calendar are not
    skipped here: they are asked about, as any window name is."""
    said = lexicon.tables["calendars"].get(lexicon.norm(words))
    return said == calendar or (said is None and lexicon.norm(words) == lexicon.norm(calendar))


# "deploy to some environments": which ones is the question, not how many approvals
_SOME_PLACES = re.compile(
    r"\b(?:some|several|a few|multiple|certain) (?:environments?|envs?|tiers?)\b", re.IGNORECASE
)
_SOME_QUESTION = "'{said}' does not say which. Name the tiers: 'on <tier> or <tier>'."


def _non_ascii(clause: Clause, questions: QuestionList) -> None:
    hidden = sorted({c for c in clause.text if c.isalnum() and not c.isascii()})
    if hidden:  # the tokenizer would drop them silently (full-width "or staging")
        questions.ask(
            "sentence",
            "The compiler reads English only, by design, so that no clause is ever half-read. "
            f"The letters {''.join(hidden)!r} are not plain ASCII letters, so this clause is "
            "refused rather than read in part; nothing is transliterated. Write it in English, "
            f"in plain ASCII letters and digits. {SUGGEST_LINE}",
        )


def _vague(raw: str, lexicon: Lexicon, questions: QuestionList) -> None:
    """The vague words of the raw clause, each asked about by the slot it stands in."""
    if some := _SOME_PLACES.search(raw):  # never asked about as a count of approvals
        questions.ask("resource", _SOME_QUESTION.format(said=some.group()), hint=())
        raw = raw[: some.start()] + raw[some.end() :]
    for slot, question in vague_hits(raw, lexicon.vague):
        questions.ask(slot, question)


def _prepared(
    clause: Clause, lexicon: Lexicon, calendars: Mapping[str, Calendar], questions: QuestionList
) -> tuple[str, list[str]]:
    """The clause in the grammar's own words and the slots a rewrite filled in; everything that
    is asked before a shape is matched (letters, windows, vague words) is asked here."""
    _non_ascii(clause, questions)
    raw = rewrite_raw(clause.text)
    text, filled = rewrite(lexicon.norm(raw), lexicon)
    _named_window(text, lexicon, calendars, questions)  # before 'friday' is read as a weekday
    windows, text = recurring_windows(text)
    if windows:  # asked before the vague table, so its 'calendar' question is this one
        questions.ask("calendar", recurring_question(windows))
    _vague(raw, lexicon, questions)
    return text, filled


def _assumed(slots: Slots) -> list[str]:
    said = slots.get(ASSUMED, [])
    return list(dict.fromkeys(str(slot) for slot in said)) if isinstance(said, list) else []


def _filled_rule(kind: str, slots: Slots, clause: Clause, source: Source) -> AnyRule:
    return RULE.validate_python(
        {
            **slots,
            "kind": kind,
            "effect": EFFECTS[kind],
            "clause_id": clause.id,
            "source": source,
            "parsed_by": "patterns",
            "signoff": {"status": "pending", "back_translation": None},
            "assumed": _assumed(slots),
        }
    )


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
    questions = QuestionList(answer_hints(lexicon, catalog, inventory))
    text, filled = _prepared(clause, lexicon, calendars, questions)
    parser = _Parser(lexicon, catalog, inventory, questions)
    kind, slots = parser.parse(text, clause.text)
    slots = merge(slots, {ASSUMED: filled})
    for slot in REQUIRED.get(kind or "", ()):
        if slot not in slots:
            questions.ask(slot)
    _every_report(kind, slots, text, catalog, questions)
    source = Source(file=clause.file, line=clause.line, sha256=clause.sha256)
    if questions.questions or kind is None:
        return Refusal(clause.id, source, clause.text, questions.questions)
    rule = _filled_rule(kind, slots, clause, source)
    for problem in validate_rule(rule, catalog, inventory, calendars):
        questions.ask_problem(problem)
    return (
        Refusal(clause.id, source, clause.text, questions.questions)
        if questions.questions
        else rule
    )
