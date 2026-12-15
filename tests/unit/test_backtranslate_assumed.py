"""The back-translation of a slot the grammar assumed: the approvers in plain English, any other
slot as its value (an approval clause that does not say "different engineers, neither of whom is
the requester" compiles with ``assumed = ["approvers"]``)."""

import json
from pathlib import Path

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ir import RULE, load_calendar
from clausewall.signoff_text.backtranslate import back_translate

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
        "Assumed, not stated in the original clause: approvers = 1 agent."
    ]


def test_one_approver_is_never_called_different() -> None:
    approvers = {"count": 1, "role": "engineer", "distinct": True, "exclude_requester": True}
    assert _assumed(assumed=["approvers"], approvers=approvers) == [
        "Assumed, not stated in the original clause: approvers = 1 engineer, not the requester "
        "(the gateway enforces it)."
    ]


def test_an_assumed_principal_actions_and_scope_read_as_plain_words() -> None:
    assert _assumed(assumed=["principal", "actions", "resource"]) == [
        "Assumed, not stated in the original clause: Who = anyone. The clause names no one, so "
        "the rule holds the calls of agents and engineers alike.",
        "Assumed, not stated in the original clause: the action words were read as Destructive, "
        "which today cover delete_environment, drop_database, recreate_environment; a db_write "
        "or db_query call is covered when the tool called or the tool its SQL is read as is one "
        "of them (the signed definitions).",
        "Assumed, not stated in the original clause: 'production' is written once, after the "
        "last action, and applies to every action listed (Destructive).",
    ]


def test_assumed_lines_come_before_the_detail() -> None:
    rule = RULE.validate_python({**P2, "assumed": ["actions"]})
    lines = back_translate(rule, CATALOG, INVENTORY, CALENDARS).splitlines()
    assert lines[8].startswith("Assumed") and lines[9].startswith("Detail")


def test_an_assumed_max_age_reads_as_plain_words() -> None:
    assert _assumed(assumed=["max_age"]) == [
        "Assumed, not stated in the original clause: 'within 30 minutes' is read as 'within the "
        "last 30 minutes': an approval counts only if it is less than 30 minutes old when the "
        "call is made."
    ]


def test_nothing_assumed_nothing_said() -> None:
    assert _assumed(assumed=[]) == []
