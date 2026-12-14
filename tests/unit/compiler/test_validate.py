import json
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ir import RULE, load_calendar
from clausewall.compiler.validate import overlap_problems, validate_rule, validate_rules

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


# ---- a prohibition that overlaps another rule ----


def ban(**patch: object):
    data = golden("P1")
    del data["calendar"]
    return RULE.validate_python({**data, "clause_id": "P9", "kind": "prohibition", **patch})


def test_prohibition_validates_clean() -> None:
    assert validate_rule(ban(), CATALOG, INVENTORY, CALENDARS) == []
    assert validate_rule(ban(actions=["post_status"], resource="any"), CATALOG, INVENTORY,
                         CALENDARS) == []  # fmt: skip


def test_a_prohibition_covering_a_whole_approval_rule_blocks() -> None:
    p2 = RULE.validate_python(golden("P2"))
    blocking, warnings = overlap_problems([p2, ban(principal="anyone")], CATALOG, INVENTORY)
    assert [(p.code, p.slot) for p in blocking] == [("unreachable_rule", "actions")]
    assert "P9 always denies every call P2 holds for approval" in blocking[0].message
    assert warnings == []


@pytest.mark.parametrize(
    ("patch", "extent"),
    [
        ({"principal": "agent"}, "some calls"),  # P2 also covers engineers
        ({"principal": "anyone", "actions": ["drop_database"]}, "some calls"),
    ],
)
def test_a_partial_overlap_with_an_approval_rule_warns(patch: dict, extent: str) -> None:
    p2 = RULE.validate_python(golden("P2"))
    blocking, warnings = overlap_problems([p2, ban(**patch)], CATALOG, INVENTORY)
    assert blocking == []
    assert [(p.code, p.slot) for p in warnings] == [("overlapping_rule", "actions")]
    assert f"P9 always denies {extent} that P2 holds for approval" in warnings[0].message
    assert "no approval lets them through" in warnings[0].message


def test_a_prohibition_making_a_deny_rule_redundant_warns() -> None:
    p1 = RULE.validate_python(golden("P1"))
    blocking, warnings = overlap_problems([p1, ban()], CATALOG, INVENTORY)
    assert blocking == [] and "every call that P1 also denies" in warnings[0].message
    assert "it is redundant there" in warnings[0].message


def test_disjoint_rules_do_not_overlap() -> None:
    rules = [RULE.validate_python(golden(cid)) for cid in IDS]
    narrow = ban(actions=["restart_service"], resource={"tiers": ["staging"]})
    assert overlap_problems([*rules, narrow], CATALOG, INVENTORY) == ([], [])
    assert overlap_problems(rules, CATALOG, INVENTORY) == ([], [])
