"""Everyday sentences written before the grammar that reads them: how many are read, none wrongly.

``tests/corpus/held_out.yaml`` is frozen (its hash is pinned here), so the share below measures the
grammar on sentences it was not fitted to one by one. A refusal of a clear sentence is only a missed
one; a rule that means something else than the sentence is a failure.
"""

import hashlib
from pathlib import Path

import pytest
import yaml

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.clauses import Clause
from clausewall.compiler.patterns import load_lexicon, parse_clause
from clausewall.ir import AnyRule, load_calendar

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
SLOPIFY = load_lexicon(vocabulary=POLICIES / "vocabulary.yaml")
FILE = ROOT / "tests" / "corpus" / "held_out.yaml"
FROZEN = "c05645d8dbcf03eea368b627125984eb545516446562706de4e67ad8dd086bca"
HELD_OUT: list[tuple[str, str]] = [(s, m) for s, m in yaml.safe_load(FILE.read_text("utf-8"))]
CLEAR = [entry for entry in HELD_OUT if not entry[1].startswith("refuse")]
ACCEPTED = 92  # of the 92 clear ones; 18 before the everyday forms, 82 before ``stated_bans``


def parse(text: str) -> AnyRule | Refusal:
    clause = Clause("H1", text, "held_out.yaml", 1, "0" * 64)
    return parse_clause(clause, CATALOG, INVENTORY, CALENDARS, lexicon=SLOPIFY)


def meaning(rule: AnyRule) -> str:
    """``rule`` in the file's words: kind (with count and seconds); who; actions; tiers."""
    kind: str = rule.kind
    if rule.kind == "approval":
        kind = f"approval {rule.approvers.count}/{rule.max_age.seconds}"
    elif rule.kind == "elevation":
        kind = f"elevation {rule.max_age.seconds}"
    tiers = rule.resource if rule.resource == "any" else ",".join(sorted(rule.resource.tiers))
    return f"{kind}; {rule.principal}; {','.join(sorted(rule.actions))}; {tiers}"


def test_the_file_is_the_one_written_before_the_grammar_changed() -> None:
    assert hashlib.sha256(FILE.read_bytes()).hexdigest() == FROZEN


@pytest.mark.parametrize(("text", "expected"), HELD_OUT, ids=lambda v: v[:50])
def test_no_held_out_sentence_is_read_wrongly(text: str, expected: str) -> None:
    result = parse(text)
    if not isinstance(result, Refusal):
        assert meaning(result) == expected


def test_the_share_of_clear_sentences_read() -> None:
    read = sum(not isinstance(parse(text), Refusal) for text, _ in CLEAR)
    assert (read, len(CLEAR)) == (ACCEPTED, 92)
