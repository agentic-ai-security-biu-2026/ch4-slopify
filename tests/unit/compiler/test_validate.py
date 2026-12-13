import json
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ir import RULE, load_calendar
from clausewall.compiler.validate import validate_rule, validate_rules

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
IDS = ["P1", "P2", "P3a", "P3b", "P4"]


def golden(clause_id: str) -> dict:
    return json.loads((ROOT / "tests" / "golden" / "ir" / f"{clause_id}.json").read_text())


def problems(clause_id: str, **patch: object) -> set[tuple[str, str]]:
    rule = RULE.validate_python({**golden(clause_id), **patch})
    return {(p.code, p.slot) for p in validate_rule(rule, CATALOG, INVENTORY, CALENDARS)}


@pytest.mark.parametrize("clause_id", IDS)
def test_golden_rules_validate_clean(clause_id: str) -> None:
    assert problems(clause_id) == set()


def test_golden_rules_are_consistent_together() -> None:
    assert validate_rules(RULE.validate_python(golden(cid)) for cid in IDS) == []


def test_neighbour_rules_validate_clean() -> None:
    assert problems("P1", actions=["restart_service"], resource={"tiers": ["staging"]}) == set()
    approvers = {"count": 3, "role": "engineer", "distinct": True, "exclude_requester": True}
    assert problems("P2", approvers=approvers, actions=["drop_database"]) == set()


@pytest.mark.parametrize(
    ("clause_id", "patch", "expected"),
    [
        ("P1", {"actions": ["Writes"]}, ("unknown_action", "actions")),
        ("P1", {"resource": {"tiers": ["prod"]}}, ("unknown_tier", "resource.tiers")),
        ("P1", {"actions": ["post_status"]}, ("resource_mismatch", "resource")),
        ("P1", {"calendar": "holidays"}, ("unknown_calendar", "calendar")),
        ("P1", {"assumed": ["approvers"]}, ("unknown_slot", "assumed")),
        ("P2", {"approvers": {"count": 0, "role": "engineer", "distinct": True,
                              "exclude_requester": True}}, ("not_positive", "approvers.count")),
        ("P2", {"max_age": {"value": -5, "unit": "minutes"}}, ("not_positive", "max_age.value")),
        ("P2", {"approvers": {"count": 2, "role": "agent", "distinct": True,
                              "exclude_requester": True}}, ("agent_approver", "approvers.role")),
        ("P2", {"approvers": {"count": 2, "role": "engineer", "distinct": False,
                              "exclude_requester": True}}, ("unsupported", "approvers.distinct")),
        ("P2", {"approvers": {"count": 2, "role": "engineer", "distinct": True,
                              "exclude_requester": False}},
         ("unsupported", "approvers.exclude_requester")),
        ("P3a", {"session_bound": False}, ("unsupported", "session_bound")),
        ("P3a", {"principal": "engineer"}, ("unsupported", "principal")),
        ("P3a", {"max_age": {"value": 0, "unit": "minutes"}}, ("not_positive", "max_age.value")),
        ("P3b", {"actions": ["Write"]}, ("evidence_mismatch", "actions")),
        ("P4", {"actions": ["Write"]}, ("evidence_mismatch", "actions")),
    ],
)  # fmt: skip
def test_problem_codes(clause_id: str, patch: dict, expected: tuple[str, str]) -> None:
    assert expected in problems(clause_id, **patch)


def test_cross_rule_problems() -> None:
    p2 = RULE.validate_python(golden("P2"))
    other = RULE.validate_python({**golden("P2"), "max_age": {"value": 1, "unit": "hours"}})
    codes = {(p.code, p.slot) for p in validate_rules([p2, other])}
    assert codes == {("duplicate_clause", "clause_id"), ("conflicting_parameter", "max_age")}
