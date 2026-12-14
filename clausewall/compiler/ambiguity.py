"""Refusals: what the offline parser returns instead of guessing.

A ``Refusal`` carries one ``Question`` per unclear slot, in plain English a platform engineer can
answer by rewording the rule. ``hint`` lists the acceptable answers where they are enumerable.
Questions are collected in a ``QuestionList``: the first question about a slot wins, so a vague
word ("big") is not asked about twice as an unknown action phrase.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from clausewall.compiler.ir import Source
from clausewall.compiler.validate import Problem

SHAPES = (
    "window: During <calendar>, no <who> may <action> on <tiers>.",
    "approval: <action> on <tiers> requires approval from <N> different engineers, "
    "neither of whom is the requester, given within the last <N> <unit>.",
    "elevation: An agent may <action> on <tiers> only with an elevation granted to it "
    "less than <N> <unit> ago in its current session.",
    "evidence: No <who> may <action> [on <tiers>] unless <evidence>.",
    "prohibition: No <who> may <action> on <tiers>.",
)

_MISSING = {
    "principal": "Who does this rule restrict: agents, engineers, or anyone?",
    "actions": "Which actions does this rule cover? Name an action group or a tool.",
    "resource": "On which environments does it apply? Name the tiers, or say 'on any environment'.",
    "calendar": "During which calendar's windows is it forbidden?",
    "approvers": "Who must approve, and how many? For example: 'from two different engineers, "
    "neither of whom is the requester'.",
    "approvers.count": "How many approvals are required? Give a number.",
    "approvers.distinct": "Must the {count} approvers be different people? The gateway counts "
    "distinct approvers only, so one engineer approving twice can never satisfy this rule; "
    "say 'different engineers' if that is the intent.",
    "approvers.exclude_requester": "May the requester approve their own request? The gateway "
    "never counts the requester's approval; say 'neither of whom is the requester'"
    " if that is the intent.",
    "max_age": "How recent must it be? Give a number and a unit, "
    "e.g. 'within the last 30 minutes'.",
    "session_bound": "Must the elevation come from the agent's current session? The gateway "
    "only honours elevations of the current session; say 'in its current session'"
    " if that is the intent.",
    "evidence": "What must the gateway already have recorded before allowing it?",
}

_PROBLEM = {
    "resource_mismatch": "These actions never target an environment, so an environment scope "
    "cannot apply ({message}). Drop the environment, or name actions that target one.",
    "unknown_calendar": "No calendar file is loaded for this ({message}). Which calendar is meant?",
    "not_positive": "This number must be positive ({message}). What is the intended value?",
    "agent_approver": "Agents can never approve. Which human role must approve?",
    "unsupported": "The gateway cannot enforce this as written: {message}. Can the rule be "
    "restated so that it can?",
    "evidence_mismatch": "The gateway does not compute this evidence for these actions "
    "({message}). Which actions should require it?",
}


@dataclass(frozen=True)
class Question:
    slot: str
    question: str
    hint: tuple[str, ...] = ()


@dataclass(frozen=True)
class Refusal:
    clause_id: str
    source: Source
    text: str
    questions: tuple[Question, ...]

    def render(self) -> str:
        lines = [f"{self.clause_id} ({self.source.file}:{self.source.line}) refused: {self.text}"]
        for q in self.questions:
            lines.append(f"  [{q.slot}] {q.question}")
            if q.hint:
                lines.append(f"      answers: {' | '.join(q.hint)}")
        return "\n".join(lines)


def _related(a: str, b: str) -> bool:
    return a == b or a.startswith(f"{b}.") or b.startswith(f"{a}.")


class QuestionList:
    """Questions in the order asked; at most one per slot (a slot and its sub-slots count once)."""

    def __init__(self, hints: Mapping[str, tuple[str, ...]]) -> None:
        self._hints = hints
        self._items: list[Question] = []

    @property
    def questions(self) -> tuple[Question, ...]:
        return tuple(self._items)

    def ask(
        self,
        slot: str,
        question: str | None = None,
        *,
        hint: tuple[str, ...] | None = None,
        **fmt: object,
    ) -> None:
        """Ask about ``slot`` unless it (or a related slot) is asked already. ``hint`` replaces
        the slot's answer list, e.g. ``()`` when the cause is a typo, not a missing value."""
        if not any(_related(slot, asked.slot) for asked in self._items):
            text = question if question is not None else _MISSING[slot].format(**fmt)
            answers = self._hints.get(slot, ()) if hint is None else hint
            self._items.append(Question(slot, text, answers))

    def ask_problem(self, problem: Problem) -> None:
        text = _PROBLEM.get(problem.code, "{message}").format(message=problem.message)
        self._items.append(Question(problem.slot, text, self._hints.get(problem.slot, ())))


@dataclass(frozen=True)
class Vague:
    slot: str
    question: str  # "{word}" is replaced by the vague phrase found
    phrases: tuple[str, ...]


def vague_hits(text: str, table: Sequence[Vague]) -> Iterator[tuple[str, str]]:
    """``(slot, question)`` for each vague phrase in ``text``, leftmost-longest, ignoring case."""
    by_phrase = {phrase: entry for entry in table for phrase in entry.phrases}
    alternatives = "|".join(re.escape(p) for p in sorted(by_phrase, key=len, reverse=True))
    for match in re.finditer(rf"\b(?:{alternatives})\b", text.lower()):
        entry = by_phrase[match.group()]
        yield entry.slot, entry.question.format(word=match.group())
