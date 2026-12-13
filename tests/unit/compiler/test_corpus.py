"""Runs tests/corpus/ambiguity.yaml and checks the parser's safety property on every input."""

from pathlib import Path

import pytest
import yaml

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.clauses import Clause, read_clauses
from clausewall.compiler.ir import load_calendar
from clausewall.compiler.patterns import parse_clause
from clausewall.compiler.validate import validate_rule

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
CORPUS = yaml.safe_load((ROOT / "tests" / "corpus" / "ambiguity.yaml").read_text())
RUNBOOK = read_clauses(POLICIES / "slopify-runbook.md", ROOT)


def corpus_clause(index: int) -> Clause:
    return Clause(f"C{index}", CORPUS[index]["text"], "tests/corpus/ambiguity.yaml", 1, "0" * 64)


@pytest.mark.parametrize("index", range(len(CORPUS)), ids=lambda i: CORPUS[i]["text"][:40])
def test_corpus_entry(index: int) -> None:
    entry = CORPUS[index]
    result = parse_clause(corpus_clause(index), CATALOG, INVENTORY, CALENDARS)
    if entry["expect"] == "compile":
        assert not isinstance(result, Refusal), result.render()
        assert result.kind == entry["kind"]
    else:
        assert entry["expect"] == "refuse"
        assert isinstance(result, Refusal), f"compiled: {result}"
        assert set(entry["slots"]) <= {q.slot for q in result.questions}, result.render()


@pytest.mark.parametrize(
    "clause",
    [*RUNBOOK, *(corpus_clause(i) for i in range(len(CORPUS)))],
    ids=lambda c: c.id,
)
def test_result_is_a_clean_rule_or_a_refusal_with_questions(clause: Clause) -> None:
    result = parse_clause(clause, CATALOG, INVENTORY, CALENDARS)
    if isinstance(result, Refusal):
        assert result.questions
        assert all(q.slot and q.question for q in result.questions)
    else:
        assert validate_rule(result, CATALOG, INVENTORY, CALENDARS) == []
