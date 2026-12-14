"""The back-translation of a slot the grammar assumed: the approvers in plain English, any other
slot as its value (an approval clause that does not say "different engineers, neither of whom is
the requester" compiles with ``assumed = ["approvers"]``)."""

import json
from pathlib import Path

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.backtranslate import back_translate
from clausewall.compiler.ir import RULE, load_calendar

ROOT = Path(__file__).resolve().parents[2]
POLICIES = ROOT / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
P2 = json.loads((ROOT / "tests" / "golden" / "ir" / "P2.json").read_text())


def _assumed(**patch: object) -> list[str]:
    rule = RULE.validate_python({**P2, **patch})
    text = back_translate(rule, CATALOG, INVENTORY, CALENDARS)
    return [line for line in text.splitlines() if line.startswith("Assumed")]


def test_assumed_approvers_read_as_plain_english() -> None:
    assert _assumed(assumed=["approvers"]) == [
        "Assumed, not stated in the original clause: approvers = 2 different engineers, the "
        "requester not among them (the gateway enforces both)."
    ]


def test_the_role_and_flags_come_from_the_rule() -> None:
    approvers = {"count": 1, "role": "agent", "distinct": False, "exclude_requester": False}
    assert _assumed(assumed=["approvers"], approvers=approvers) == [
        "Assumed, not stated in the original clause: approvers = 1 agents."
    ]


def test_other_slots_keep_their_value() -> None:
    assert _assumed(assumed=["max_age"]) == [
        'Assumed, not stated in the original clause: max_age = {"unit": "minutes", "value": 30}'
    ]


def test_nothing_assumed_nothing_said() -> None:
    assert _assumed() == []
