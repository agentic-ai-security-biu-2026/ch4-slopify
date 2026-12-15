"""The grammar, as the compiler itself has it: its shapes, its answer lists, and its checker.

Nothing here is a copy. The shapes and the per-slot answers are the hints a ``Refusal`` carries
(``hints.answer_hints``), built from the core lexicon and this policy set's catalog, inventory and
vocabulary; the examples are the runbook's own clauses that parse today. A proposal is checked
exactly as ``clausewall compile`` checks one bullet: written as a runbook bullet, split by
``split_clauses``, parsed by ``build.parse`` and back-translated by ``back_translate``.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import BuildError, Inputs, load_inputs, parse, uses_claims
from clausewall.compiler.clauses import ClauseError, split_clauses
from clausewall.compiler.hints import answer_hints
from clausewall.compiler.ir import AnyRule
from clausewall.signoff_text.backtranslate import back_translate

PROPOSAL_FILE = "suggestion"  # provenance of a proposal checked in memory; never a real path
MAX_EXAMPLES = 8
NOTE_PREFIX = "<!-- Suggested by `clausewall suggest` from:"
NOTE_SUFFIX = " -->"


@dataclass(frozen=True)
class Accepted:
    sentence: str
    rule: AnyRule
    back_translation: str


@dataclass(frozen=True)
class Refused:
    sentence: str
    feedback: str  # the compiler's own refusal text (questions and answers), or why it failed


Checked = Accepted | Refused


@dataclass(frozen=True)
class Grammar:
    inputs: Inputs
    hints: Mapping[str, tuple[str, ...]]

    @property
    def shapes(self) -> tuple[str, ...]:
        return self.hints["sentence"]

    @property
    def action_phrases(self) -> Mapping[str, tuple[str, ...]]:
        raw = self.inputs.lexicon.raw.get("actions", {})
        return {target: tuple(phrases) for target, phrases in raw.items()}

    @property
    def clause_ids(self) -> frozenset[str]:
        return frozenset(c.id for c in self.inputs.clauses)

    def examples(self) -> tuple[str, ...]:
        """Runbook sentences the grammar accepts today (at most ``MAX_EXAMPLES``)."""
        found = []
        for clause in self.inputs.clauses:
            if not isinstance(parse(self.inputs, clause), Refusal):
                found.append(clause.text)
        return tuple(found[:MAX_EXAMPLES])

    def check(self, sentence: str, clause_id: str = "S1") -> Checked:
        """``sentence`` as one runbook bullet, through the compiler's own path."""
        try:
            clauses = split_clauses(bullet(clause_id, sentence), PROPOSAL_FILE)
        except ClauseError as exc:
            return Refused(sentence, f"not a single runbook bullet: {exc}")
        if len(clauses) != 1:
            return Refused(sentence, "not exactly one runbook bullet")
        parsed = parse(self.inputs, clauses[0])
        if isinstance(parsed, Refusal):
            return Refused(sentence, parsed.render())
        try:
            return Accepted(clauses[0].text, parsed, self._back_translate(parsed))
        except BuildError as exc:
            return Refused(sentence, str(exc))

    def _back_translate(self, rule: AnyRule) -> str:
        inputs = self.inputs  # the same refusal as build._text: no claims table, no claims rule
        if uses_claims(rule) and inputs.claims is None:
            raise BuildError(f"rule {rule.clause_id} is about claims, but there is no claims table")
        return back_translate(
            rule, inputs.catalog, inputs.inventory, inputs.calendars, inputs.claims
        )


def load_grammar(root: Path, runbook: Path, policies_dir: Path) -> Grammar:
    """The grammar of the policy set in ``policies_dir`` (the files ``compile`` reads)."""
    inputs = load_inputs(root, runbook, policies_dir)
    return Grammar(inputs, answer_hints(inputs.lexicon, inputs.catalog, inputs.inventory))


def bullet(clause_id: str, sentence: str) -> str:
    return f"- **{clause_id}** — {sentence}\n"


def runbook_block(clause_id: str, sentence: str, original: str) -> str:
    """The suggested runbook text: the English bullet, then (after a blank line, as a one-line
    HTML comment, which the splitter skips: indented prose after a blank line would be joined to
    the clause, and prose that reads as a rule is refused) the original sentence kept as a note.
    Checked to split to exactly the one clause; the note is dropped if it would not."""
    quoted = original.replace("*", "").replace("`", "'").replace('"', "'").replace("\n", " ")
    quoted = quoted.replace("--", "- -").replace("<", "(").replace(">", ")")
    block = f'{bullet(clause_id, sentence)}\n{NOTE_PREFIX} "{quoted}"{NOTE_SUFFIX}\n'
    try:
        clauses = split_clauses(block, PROPOSAL_FILE)
    except ClauseError:
        return bullet(clause_id, sentence)
    return (
        block if len(clauses) == 1 and clauses[0].text == sentence else bullet(clause_id, sentence)
    )
