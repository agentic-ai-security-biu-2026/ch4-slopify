"""A parser over the demo policy set, for the tests of single sentences."""

from dataclasses import dataclass
from pathlib import Path

import pytest

from clausewall.catalog import Catalog, Inventory, load_catalog, load_inventory
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.clauses import Clause
from clausewall.compiler.ir import AnyRule, Calendar, load_calendar
from clausewall.compiler.lexicon import Lexicon, load_lexicon
from clausewall.compiler.patterns import parse_clause

POLICIES = Path(__file__).resolve().parents[3] / "policies"


@dataclass(frozen=True)
class Grammar:
    catalog: Catalog
    inventory: Inventory
    calendars: dict[str, Calendar]
    lexicon: Lexicon

    def parse(self, text: str) -> AnyRule | Refusal:
        clause = Clause("T1", text, "t.md", 1, "0" * 64)
        return parse_clause(
            clause, self.catalog, self.inventory, self.calendars, lexicon=self.lexicon
        )

    def rule(self, text: str) -> AnyRule:
        """The rule ``text`` compiles to; fails with the questions if it is refused."""
        result = self.parse(text)
        assert not isinstance(result, Refusal), result.render()
        return result

    def asked(self, text: str) -> str:
        """Every question of the refusal of ``text``, as printed; fails if it compiles."""
        result = self.parse(text)
        assert isinstance(result, Refusal), f"compiled: {result}"
        assert result.questions
        return "\n".join(f"[{q.slot}] {q.question}" for q in result.questions)


@pytest.fixture(scope="session")
def grammar() -> Grammar:
    return Grammar(
        load_catalog(POLICIES / "tools.yaml"),
        load_inventory(POLICIES / "inventory.yaml"),
        {"freeze": load_calendar(POLICIES / "freeze.yaml")},
        load_lexicon(vocabulary=POLICIES / "vocabulary.yaml"),
    )
