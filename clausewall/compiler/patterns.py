"""Offline English → IR parser: a small grammar over a controlled vocabulary. No LLM, no guessing.

A clause is normalized (lowercase words and commas, determiners dropped, lemmas applied; see
``lexicon.py``) and then matched against exactly one rule shape, picked by its marker:

    window       "during <calendar>, no <who> may <action> on <tiers>"   (``window_shape``)
    approval     "<action> on <tiers> requires approval from <approvers> ..."   (``approval_shape``)
    elevation    "<who> may <action> on <tiers> only with an elevation ..."   (``elevation_shape``)
    evidence     "no <who> may <action> [on <tiers>] unless <evidence>"   (``evidence_shape``)
    prohibition  "no <who> may <action> on <tiers>", no marker at all   (``prohibition_shape``)

Shapes that are recognized only to be refused (two rules in one bullet, the passive with an agent,
"Never let ...") are detected before any slot is read (``misshapen.py``). Each shape cuts the
sentence into slot phrases (``phrases.py``), and each phrase must be consumed completely. Anything
vague, unknown, missing or left over becomes a question in a ``Refusal``; a filled rule must also
pass ``validate_rule`` with no problems. A refusal that can name the rule meant prints it as a
sentence, read back by this parser before it is offered.
"""

import re
from collections.abc import Mapping
from dataclasses import replace

from clausewall.catalog import Catalog, Inventory
from clausewall.compiler.advice import (
    conditional_permission,
    forbidden_half,
    must_approve,
    two_conditions,
)
from clausewall.compiler.ambiguity import QuestionList, Refusal, vague_hits
from clausewall.compiler.approval_shape import UNLESS_APPROVED
from clausewall.compiler.clauses import Clause
from clausewall.compiler.elevation_shape import ElevationShape
from clausewall.compiler.everyday import repeated_word_question
from clausewall.compiler.evidence_shape import EvidenceShape, condition_question
from clausewall.compiler.hints import SUGGEST_LINE, answer_hints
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
from clausewall.compiler.recurring import question as recurring_question
from clausewall.compiler.recurring import recurring_windows
from clausewall.compiler.rewrites import rewrite, rewrite_raw
from clausewall.compiler.slots import ASSUMED, Slots, merge
from clausewall.compiler.symbols import symbol_question
from clausewall.compiler.synonyms import spoken_raw
from clausewall.compiler.togetherness import (
    all_agents_question,
    pointer_question,
    trailing_condition_question,
)
from clausewall.compiler.validate import validate_rule
from clausewall.compiler.window_shape import WindowShape, named_window
from clausewall.ir import RULE, AnyRule, Calendar, Source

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

# "<who> may <action> only with approval ...": the approval rule in the elevation's form
_ONLY_WITH_APPROVAL = re.compile(r" only with (?:\S+ )?approval\b")
_HELD = re.compile(r"no .+ without approval .*\b(?:within|last|less than)\b")
# "unless it has an elevation ...", "only if they have an elevation ...": an elevation as a
# possession; the grammar writes it "only with" / "without an elevation"
_HAS_ELEVATION = re.compile(
    r"(?:it|they|agent|he|she) (?:has|have|hold|holds|get|gets) elevation\b"
)


# "two engineers must approve X" with no age: not rewritten to "X requires approval from ..."
_APPROVE = re.compile(r" (?:must|shall|have to|has to|need to|should) (?:first )?approve\b")


class _Parser(WindowShape, EvidenceShape, ElevationShape):
    def parse(self, text: str, raw: str) -> tuple[str | None, Slots]:
        text = self._approval_noun(text)
        if (all_of := all_agents_question(text)) is not None:
            self.q.ask("sentence", all_of, hint=())
            return None, {}
        wrong = self._kept_words(text, raw) or misshapen(
            text, raw, self.lex.tables["principals"], self.suggestion, self._compiles
        )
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
            return self._without(text) if kind == "without" else self._unless(text, raw)
        slots = getattr(self, f"_{kind}")(text)
        return ("elevation" if kind == "expiry" else kind), slots

    def _kept_words(self, text: str, raw: str) -> str | None:
        """The refusals that print the rule to write in the author's own words (``advice``)."""
        return (
            two_conditions(raw, self._compiles)
            or forbidden_half(raw, self._compiles)
            # "may X only with approval from ... within ..." is "no ... without approval" by now
            or (None if _HELD.match(text) else conditional_permission(raw, self._compiles))
            or (must_approve(raw) if _APPROVE.search(text) else None)
        )

    def _condition_form(self, text: str, raw: str) -> str | None:
        """A condition written in a form the grammar does not read, refused with the form it
        does read (not with the questions of the shape its marker happened to pick)."""
        if _ONLY_WITH_APPROVAL.search(text):
            return (
                "'only with approval ...' states an approval, and an approval is written as a "
                "prohibition the approval lifts: 'No <who> may <action> on <tiers> without "
                "approval from <N> different engineers, neither of whom is the requester, given "
                "within the last <N> <unit>.' ('<who> may <action> on <tiers> only with approval "
                "from ...' is read too, with no other 'only', negation or condition in it.)"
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
            return condition_question(only["cond"]) or only_condition(raw, self._compiles)
        return None

    def _compiles(self, sentence: str) -> bool:
        """Does ``sentence`` fill every slot of a shape, with nothing to ask?"""
        if repeated_word_question(sentence) or symbol_question(sentence):
            return False
        if pointer_question(sentence, self.lex):
            return False
        quiet = QuestionList({})
        text, _ = rewrite(self.lex.norm(rewrite_raw(sentence)), self.lex)
        kind, slots = type(self)(self.lex, self.catalog, self.inventory, quiet).parse(
            text, sentence
        )
        if slots.get("principal") == "engineer":
            return False  # engineers never call tools through the gateway
        return kind in REQUIRED and not quiet.questions and slots.keys() >= set(REQUIRED[kind])

    def _mixed(self, text: str, raw: str, found: list[str]) -> str:
        """Why a sentence with two condition markers is refused, naming what each one really is:
        'unless it is an emergency' is an exception, not evidence; 'unless approved by ...' and
        'without approval ...' are the approval shape."""
        names = {"evidence": "evidence", "without": "approval", "expiry": "elevation"}
        kinds = [names.get(kind, kind) for kind in found]
        if "evidence" in found:
            condition = text.split(" unless ", 1)[1]
            if UNLESS_APPROVED.fullmatch(condition):
                kinds[found.index("evidence")] = "approval"
            elif condition not in self.lex.tables["evidence"]:
                said = re.search(r"\bunless\b\s*(?P<c>.*?)[.\s]*$", raw, re.IGNORECASE)
                condition = said["c"] if said else condition
                return (
                    f"'unless {condition}' is an exception, and '{condition}' is nothing the "
                    "gateway records: a rule is lifted only by approvals, an elevation or recorded "
                    "evidence. Write the condition as one of those; a rule with no "
                    "exception holds at all times."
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

    def _without(self, text: str) -> tuple[str | None, Slots]:
        """'no <who> may <action> without <approval | elevation> ...': the negative forms."""
        core, condition = text.split(" without ", 1)
        permission = self.match_core(core)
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
        slots = self.prohibition(core, "without")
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


# "report an action as completed": the words name a claim, but Report is every status post
_CLAIM = re.compile(r"\bas (?:completed|complete|done|finished|executed|succeeded)\b")
_EVERY_REPORT = (
    "This would block every status post (the whole Report group: {tools}), not only reports "
    "that claim an action completed: a prohibition has no condition, so it denies them all. Say "
    "what makes a report allowed: 'No agent may report an action as completed unless the "
    "gateway recorded that action as executed.'"
)


_ENGINEERS_ONLY = (
    "This rule restricts engineers only, and engineers never call tools through the gateway: "
    "they approve and elevate, and the baseline permits them nothing else. The rule would hold "
    "no call, so it is refused rather than signed and never applied. Write it about agents ('No "
    "agent may ...') or about anyone ('No one may ...')."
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
    if (unread := symbol_question(clause.text)) is not None:
        questions.ask("symbol", unread, hint=())
    if (pointer := pointer_question(clause.text, lexicon)) is not None:
        questions.ask("actions", pointer, hint=())
    if (twice := repeated_word_question(clause.text)) is not None:
        questions.ask("repeated", twice, hint=())
    raw = rewrite_raw(clause.text)
    text, filled = rewrite(lexicon.norm(raw), lexicon)
    named_window(text, lexicon, calendars, questions)  # before 'friday' is read as a weekday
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
    said = replace(clause, text=spoken_raw(clause.text))  # no "Please", no ", full stop"
    text, filled = _prepared(said, lexicon, calendars, questions)
    if split := trailing_condition_question(said.text, lexicon):
        questions.ask("resource", split, hint=())
    parser = _Parser(lexicon, catalog, inventory, questions)
    kind, slots = parser.parse(text, said.text)
    slots = merge(slots, {ASSUMED: filled})
    for slot in REQUIRED.get(kind or "", ()):
        if slot not in slots:
            questions.ask(slot)
    _every_report(kind, slots, text, catalog, questions)
    if slots.get("principal") == "engineer":
        questions.ask("principal", _ENGINEERS_ONLY, hint=())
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
