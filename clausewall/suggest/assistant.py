"""The proposal loop: ask, check with the grammar, feed the refusal back, at most N times.

The model is any ``clausewall.llm.model.Model`` (the live adapters, or a fake in tests). A proposal
is never shown as accepted unless ``Grammar.check`` accepted it in this run; the model's own text
is never trusted to say so. The loop writes nothing.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from clausewall.llm.model import Entry, Model, ModelError, Turn, UserText
from clausewall.suggest.budget import Budget, BudgetError
from clausewall.suggest.grammar import Accepted, Grammar, Refused
from clausewall.suggest.prompt import (
    TRANSLATE_SYSTEM,
    declined_reason,
    extract_sentence,
    first_message,
    retry_message,
    system_prompt,
    translate_message,
)
from clausewall.suggest.sanitize import clean_text

MAX_ATTEMPTS = 3
NO_SENTENCE = (
    "Your reply had no sentence in a <rule> element. Reply with only: <rule>your sentence</rule>"
)


@dataclass(frozen=True)
class Attempt:
    reply: str  # the model's text, as received
    proposal: str | None  # the sentence taken from it, if any
    feedback: str | None  # the grammar's refusal (or why nothing was taken); None if accepted


@dataclass(frozen=True)
class Translator:
    """A separate model for the translation: a fresh instance, called once, that sees only the
    compiler's English back-translation and a language name, never the user's sentence."""

    model: Model
    language: str


@dataclass(frozen=True)
class Suggestion:
    original: str
    attempts: tuple[Attempt, ...]
    accepted: Accepted | None
    stopped: str | None  # why the loop ended without an accepted proposal
    spent_usd: float
    translation: str | None = None  # machine translation of the back-translation, for reading


def _ask(model: Model, system: str, conversation: Sequence[Entry], budget: Budget) -> Turn:
    chars = len(system) + sum(len(e.text) for e in conversation if isinstance(e, UserText | Turn))
    budget.reserve(chars)
    turn = model.turn(system, (), conversation)
    budget.settle(turn.usage)
    return turn


def suggest(
    original: str,
    grammar: Grammar,
    model: Model,
    budget: Budget,
    attempts: int = MAX_ATTEMPTS,
    translator: Translator | None = None,
) -> Suggestion:
    """Propose a controlled-English rule for ``original`` (already sanitized)."""
    system = system_prompt(grammar)
    conversation: list[Entry] = [UserText(first_message(original))]
    done: list[Attempt] = []
    stopped: str | None = None
    for _ in range(attempts):
        try:
            turn = _ask(model, system, conversation, budget)
        except (BudgetError, ModelError) as exc:
            stopped = f"stopped before an accepted proposal: {exc}"
            break
        reason = declined_reason(turn.text)
        if reason is not None:
            done.append(Attempt(turn.text, None, None))
            stopped = f"the model made no proposal: {reason}"
            break
        proposal = extract_sentence(turn.text)
        checked = grammar.check(proposal) if proposal else Refused("", NO_SENTENCE)
        if isinstance(checked, Accepted):
            done.append(Attempt(turn.text, proposal, None))
            text = _translation(checked, translator, budget) if translator else None
            return Suggestion(original, tuple(done), checked, None, budget.spent, text)
        done.append(Attempt(turn.text, proposal, checked.feedback))
        conversation += [turn, UserText(retry_message(checked.feedback))]
    else:
        stopped = f"the grammar refused all {attempts} proposals"
    return Suggestion(original, tuple(done), None, stopped, budget.spent)


def _translation(accepted: Accepted, translator: Translator, budget: Budget) -> str | None:
    """The back-translation in ``translator.language``, for reading only; None if the call
    cannot be made. The request holds the compiler's English and the language name only."""
    message = UserText(translate_message(translator.language, accepted.back_translation))
    try:
        turn = _ask(translator.model, TRANSLATE_SYSTEM, [message], budget)
    except (BudgetError, ModelError):
        return None
    return turn.text.strip() or None


def safe_reply(text: str, limit: int = 300) -> str:
    """A model reply as it may be echoed on a terminal: no control characters, bounded."""
    cleaned = clean_text(text)
    return cleaned if len(cleaned) <= limit else f"{cleaned[:limit]}..."
