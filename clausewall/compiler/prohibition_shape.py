"""The prohibition, "no <who> may <action> on <tiers>", and the core every other shape shares.

The negation may be written "no <who> may|shall" or "<who> may|must|shall not|never" ("can" and
"cannot" are read as "may" and "may not"), "<who> are prohibited from|forbidden to|not allowed
to", "<action> ... is forbidden [for <who>]", or as an imperative, "Never|Do not <action>". A
form that names no one binds anyone, and records ``principal`` in ``assumed``. A second negation
("may never not") is refused.

A permission ("Agents may deploy to staging") is refused without its opposite filled in: offering
"No agent may deploy on staging" would invite signing the reverse of what was written. A sentence
that matches no shape is told which shape it came closest to and what that shape still needs, and
about a misspelt grammar word or principal ("musnt", "agnets"), which is never corrected.
"""

import re
from typing import NamedTuple

from clausewall.catalog import Catalog, Inventory
from clausewall.compiler.after_action import calendar_question
from clausewall.compiler.ambiguity import SHAPES, QuestionList, vague_hits
from clausewall.compiler.hints import SUGGEST_LINE
from clausewall.compiler.lexicon import ActionKey, Lexicon
from clausewall.compiler.phrases import SlotReader
from clausewall.compiler.slots import ASSUMED, Slots, merge
from clausewall.compiler.spelling import did_you_mean, typos
from clausewall.compiler.suggestions import any_ban, rule_sentence
from clausewall.compiler.togetherness import all_question, and_question, leads_with_all

_CORES = (  # (pattern, is a prohibition); the first match wins
    (re.compile(r"no (?P<who>.+?) (?:may|shall) (?P<act>.+)"), True),
    (re.compile(r"(?P<who>.+?) (?:may|must|shall) (?:not|never) (?P<act>.+)"), True),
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

_ONLY = re.compile(r"only (?P<who>.+)")  # "only engineers may ...": an allow-list
# "it is not true that agents may ...", "it is not the case that ...": "that" is already dropped
_OUTER_NEGATION = re.compile(r"it is not (?:true|case|so) (?P<who>.+)")
_OUTER_LEAD = "'It is not true that ...' negates a whole sentence, and that is never guessed at."
_NEGATED_BAN = (
    " Here it negates a prohibition, which grants a permission; a rule can only restrict."
)
_ALLOW_LIST = {"engineer": "agent"}  # who else an allow-list forbids
_ONLY_AGENTS = (
    "'only agents may ...' would forbid it to engineers, and engineers never call tools through "
    "the gateway: there is nothing to forbid. Delete this bullet, or write what agents may not do."
)

_CLOSEST = (  # (word in the sentence, shape it is closest to, what that shape still needs)
    ("approv", "approval", "'requires approval from <N> different engineers, neither of whom "
     "is the requester, given within the last <N> <unit>'"),
    ("elevat", "elevation", "'only with an elevation granted to it less than <N> <unit> ago in "
     "its current session'"),
    ("freeze", "window", "'During <calendar>, no <who> may <action> on <tiers>'"),
)  # fmt: skip
_PROHIBITION = "the prohibition shape, '" + SHAPES[4].split(": ", 1)[1].rstrip(".") + "'"


class Core(NamedTuple):
    negative: bool  # is a prohibition
    who: str  # the who phrase, or "" for anyone
    act: str  # the action phrase
    # no one is written and the form does not say it binds anyone ("DB drops are forbidden"):
    # the read-back lists ``principal`` as assumed
    unnamed: bool = False
    # "<who> may not <action>", "never <action>": "all" and "and" in the action are open
    modal: bool = True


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


# words one letter from a grammar word and spelt as meant
_SPELT_RIGHT = frozenset({"approve", "approved", "approves", "approver", "approvers"})


class ProhibitionShape:
    def __init__(
        self, lexicon: Lexicon, catalog: Catalog, inventory: Inventory, questions: QuestionList
    ) -> None:
        self.lex, self.q = lexicon, questions
        self.catalog, self.inventory = catalog, inventory
        tiers = tuple(sorted({env.tier for env in inventory.environments}))
        self.environments = {env.id.lower(): env.tier for env in inventory.environments}
        self.slots = SlotReader(lexicon, catalog, questions, tiers, self.environments)

    def parse(self, text: str, raw: str) -> tuple[str | None, Slots]:
        """The shape of the normalized sentence and its slots (``patterns``)."""
        raise NotImplementedError

    def _prohibition_shape(self, text: str, raw: str) -> tuple[str | None, Slots]:
        core = self.match_core(text)
        if core is None or not core[0]:
            self.q.ask("sentence", self._closest(text, raw, core))
            return None, {}
        return "prohibition", self.core_slots(core)

    def prohibition(self, core: str, marker: str) -> Slots:
        match = self.match_core(core)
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
        return self.core_slots(match)

    def match_core(self, core: str) -> Core | None:
        passive = _PASSIVE.fullmatch(core)
        if passive and passive["obj"] not in self.lex.tables["principals"]:
            return Core(True, "", f"{passive['verb']} {passive['obj']}{passive['rest']}")
        if forbidden := _FORBIDDEN.fullmatch(core):
            return Core(True, forbidden["who"] or "", forbidden["act"], not forbidden["who"], False)
        if barred := _BARRED.fullmatch(core):
            return Core(True, barred["who"], barred["act"])
        if imperative := _IMPERATIVE.fullmatch(core):
            return Core(True, "", imperative["act"], True)  # binds anyone: the read-back says so
        for pattern, negative in _CORES:
            if match := pattern.fullmatch(core):
                return Core(negative, match["who"], match["act"])
        return None

    def core_slots(self, core: Core) -> Slots:
        negative, who, act, unnamed, modal = core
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
        return merge(principal, self.held_actions(act, forbidden=negative and modal, modal=modal))

    def held_actions(self, act: str, *, forbidden: bool, modal: bool = False) -> Slots:
        """The actions and location of ``act``; "all" in it is asked about, and so is "and"
        between the actions of a prohibition (elsewhere it is read as each, and assumed)."""
        leading = modal and leads_with_all(act)
        slots = self.slots.action_scope(act.split(" ", 1)[1] if leading else act)
        if "actions" not in slots and not leading:
            return slots  # asked about already
        if (question := all_question(act, leading=leading)) is not None:
            self.q.ask("actions", question, hint=())
        rest = act
        for pattern in self.slots.scopes:
            rest = re.sub(pattern, " ", rest)
        rest = " ".join(rest.split())
        if " and " not in rest or ActionKey(text=rest) in self.lex.actions:
            return slots
        if forbidden:
            self.q.ask("actions", and_question(rest), hint=())
        return merge(slots, {ASSUMED: ["actions"]})

    def _closest(self, text: str, raw: str, core: Core | None) -> str:
        """The generic refusal, made specific where that is cheap to work out."""
        hint = next(  # the first entry of the table that matches, not the leftmost word
            (h.question for h in self.lex.shape_hints if any(vague_hits(raw, (h,)))), ""
        )
        lead = "No supported rule shape matches this sentence."
        if core is not None:  # '<who> may <action>' with no prohibition
            return _join(f"{lead} Closest: {_PROHIBITION}.", self._permission(core, raw), hint)
        if around := self._around_calendar(text):
            return calendar_question(around)
        spelling = did_you_mean(self._grammar_typos(text.split()))
        for word, shape, needs in _CLOSEST:
            if word in text:
                closest = f"{lead} Closest: the {shape} shape, which still needs {needs}."
                return _join(closest, spelling, hint, SUGGEST_LINE)
        closest = f"{lead} Closest: {_PROHIBITION}, but no '<who> may' or 'no <who> may' was found."
        return _join(closest, spelling, hint, SUGGEST_LINE)

    def _around_calendar(self, text: str) -> str | None:
        """'outside change freezes', 'until the freeze ends': time around a calendar's windows."""
        names = "|".join(map(re.escape, sorted(self.lex.tables["calendars"], key=len)[::-1]))
        where = r"outside(?: of)?|except(?: during| in)?|before|after|until|not during"
        match = re.search(rf"\b(?:{where}) (?:{names})\w*", text) if names else None
        return match.group() if match else None

    def _grammar_typos(self, words: list[str]) -> list[tuple[str, str]]:
        """Misspelt grammar words and principals, for the generic refusal."""
        found: list[tuple[str, str]] = []
        for table in _GRAMMAR_WORDS:
            left = [w for w in words if w not in dict(found) and w not in _SPELT_RIGHT]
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
        if allowed == "agent":
            return _ONLY_AGENTS
        if only is None or allowed not in _ALLOW_LIST:
            # never the opposite filled in: "Agents may deploy to staging" offered as "No agent
            # may deploy on staging" would invite signing the reverse of what was written
            return (
                "It grants a permission, and Clausewall compiles only restrictions: a call no "
                "rule restricts is already allowed, so this sentence has nothing to compile. If a "
                "restriction is meant, write it as one ('No <who> may <action> on <tiers>.'), or "
                "add the condition the permission needs ('... only with an elevation ...')."
            )
        rule = self.suggestion(_ALLOW_LIST[allowed], act)
        return (
            f"'only {only['who']} may ...' is an allow-list: it permits {allowed}s and forbids "
            "everyone else, but a rule can only forbid. Write the prohibition for everyone else "
            f"instead: {repr(rule) if rule else any_ban(act)}"
        )

    def _outer_negation(self, who: str, act: str) -> str:
        """'It is not true that <who> may ...': the negation of a whole sentence is not read."""
        if who.startswith("no ") or re.search(r" (?:not|never)$", who):
            return _OUTER_LEAD + _NEGATED_BAN
        rule = self.suggestion(who, act)
        return f"{_OUTER_LEAD} State the prohibition itself: {repr(rule) if rule else any_ban(act)}"

    def suggestion(self, who: str, act: str) -> str | None:
        """'No <who> may <act>' rendered from the slots it fills, with its condition, if it fills
        them all without a question and the rendered sentence reads back to the same rule."""
        kind, slots, asked = self._quietly(f"no {who} may {act}")
        sentence = rule_sentence(kind, slots, self.lex, self.catalog)
        who_is = slots.get("principal")  # nobody but an agent is ever granted an elevation
        if who_is == "engineer" or (kind == "elevation" and who_is != "agent"):
            return None
        if asked or sentence is None:
            return None
        again, read, asked = self._quietly(self.lex.norm(sentence), sentence)
        meant = {k: v for k, v in slots.items() if k != ASSUMED}
        same = kind == again and meant == {k: v for k, v in read.items() if k != ASSUMED}
        return sentence if same and not asked else None

    def _quietly(self, text: str, raw: str = "") -> tuple[str | None, Slots, bool]:
        """The shape and slots of a normalized sentence, and whether anything had to be asked."""
        quiet = QuestionList({})
        parser = type(self)(self.lex, self.catalog, self.inventory, quiet)
        kind, slots = parser.parse(text, raw or text)
        return kind, slots, bool(quiet.questions)


def _join(*parts: str) -> str:
    return " ".join(part for part in parts if part)
