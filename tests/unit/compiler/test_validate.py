import json
import re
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


def test_a_ban_on_agents_covering_the_agent_half_of_an_anyone_approval_blocks() -> None:
    p2 = RULE.validate_python(golden("P2"))  # P2 names anyone: agents and engineers
    blocking, warnings = overlap_problems([p2, ban(principal="agent")], CATALOG, INVENTORY)
    assert [(p.code, p.slot) for p in blocking] == [("unreachable_rule", "actions")]
    message = blocking[0].message
    assert "P9 always denies every call P2 holds for approval when agents make it" in message
    assert "engineers" not in message.split("(")[0]  # the engineer half is still reachable
    assert warnings == []


def test_a_ban_on_engineers_covering_the_engineer_half_blocks_too() -> None:
    p2 = RULE.validate_python(golden("P2"))
    blocking, _ = overlap_problems([p2, ban(principal="engineer")], CATALOG, INVENTORY)
    assert "holds for approval when engineers make it" in blocking[0].message


@pytest.mark.parametrize(
    ("patch", "extent"),
    [
        ({"principal": "anyone", "actions": ["drop_database"]}, "some calls"),
        ({"principal": "agent", "actions": ["drop_database"]}, "some calls"),
    ],
)
def test_a_partial_overlap_with_an_approval_rule_warns(patch: dict, extent: str) -> None:
    p2 = RULE.validate_python(golden("P2"))
    blocking, warnings = overlap_problems([p2, ban(**patch)], CATALOG, INVENTORY)
    assert blocking == []
    assert [(p.code, p.slot) for p in warnings] == [("overlapping_rule", "actions")]
    assert f"P9 always denies {extent} that P2 holds for approval" in warnings[0].message
    assert "(drop_database): no approval lets those through" in warnings[0].message


def test_a_prohibition_making_a_deny_rule_redundant_warns() -> None:
    p1 = RULE.validate_python(golden("P1"))
    blocking, warnings = overlap_problems([p1, ban()], CATALOG, INVENTORY)
    assert blocking == [] and "every call that P1 also denies" in warnings[0].message
    assert warnings[0].message.endswith("P1 is redundant there")


def test_disjoint_rules_do_not_overlap() -> None:
    rules = [RULE.validate_python(golden(cid)) for cid in IDS]
    narrow = ban(actions=["restart_service"], resource={"tiers": ["staging"]})
    assert overlap_problems([*rules, narrow], CATALOG, INVENTORY) == ([], [])
    assert overlap_problems(rules, CATALOG, INVENTORY) == ([], [])


# ---- a rule wholly inside another rule of the same kind and condition ----


def window(**patch: object):
    return RULE.validate_python({**golden("P1"), "clause_id": "P9", **patch})


def test_a_freeze_rule_inside_a_broader_freeze_rule_warns() -> None:
    p1 = RULE.validate_python(golden("P1"))
    narrow = window(actions=["db_write"])
    blocking, warnings = overlap_problems([p1, narrow], CATALOG, INVENTORY)
    assert blocking == []
    assert [(p.code, p.slot) for p in warnings] == [("overlapping_rule", "actions")]
    assert warnings[0].message.startswith("P9 is redundant: P1 already governs every call")
    assert warnings[0].message.endswith("the same way (db_write)")


def test_the_same_rule_twice_is_an_error_not_a_warning() -> None:
    p1 = RULE.validate_python(golden("P1"))
    blocking, warnings = overlap_problems([p1, window()], CATALOG, INVENTORY)
    assert [(p.code, p.slot) for p in blocking] == [("duplicate_rule", "clause_id")]
    assert blocking[0].message.startswith("P9 is the same rule as P1")
    assert warnings == []


@pytest.mark.parametrize("make", [ban, window])
def test_a_duplicate_ignores_the_order_of_actions_and_tiers(make) -> None:  # type: ignore[no-untyped-def]
    one = make(actions=["db_write", "deploy"], resource={"tiers": ["production", "staging"]})
    two = make(actions=["deploy", "db_write"], resource={"tiers": ["staging", "production"]})
    blocking, warnings = overlap_problems(
        [one, two.model_copy(update={"clause_id": "P8"})], CATALOG, INVENTORY
    )
    assert [p.message.split(" (")[0] for p in blocking] == ["P8 is the same rule as P9"]
    assert warnings == []


def test_the_same_scope_with_another_condition_is_not_a_duplicate() -> None:
    p3a = RULE.validate_python(golden("P3a"))
    other = RULE.validate_python(
        {**golden("P3a"), "clause_id": "P9", "max_age": {"value": 5, "unit": "minutes"}}
    )
    assert overlap_problems([p3a, other], CATALOG, INVENTORY)[0] == []


def test_two_prohibitions_overlapping_both_ways_warn_once_per_pair() -> None:
    wide = ban(clause_id="P8", actions=["Write"])
    narrow = ban(actions=["db_write"])
    blocking, warnings = overlap_problems([wide, narrow], CATALOG, INVENTORY)
    assert blocking == []
    assert len(warnings) == 1 and "\n" not in warnings[0].message
    message = warnings[0].message
    assert message.startswith("P8 always denies every call that P9 also denies (")
    assert "; also" not in message and "P9 always denies" not in message  # one line per pair


def test_many_overlapping_rules_give_at_most_one_warning_per_pair() -> None:
    rules = [ban(clause_id=f"B{i}", actions=["Write"], principal=p) for i, p in
             enumerate(("agent", "anyone"))]  # fmt: skip
    rules += [window(clause_id="W1"), window(clause_id="W2", actions=["db_write"])]
    _, warnings = overlap_problems(rules, CATALOG, INVENTORY)
    pairs = [frozenset(re.findall(r"\b[BW]\d\b", w.message)) for w in warnings]
    assert len(pairs) == len(set(pairs))


@pytest.mark.parametrize(
    "patch",
    [
        {"actions": ["db_write"], "resource": {"tiers": ["production", "staging"]}},  # wider
        {"actions": ["db_write"], "principal": "anyone"},  # engineers too
    ],
)
def test_a_rule_reaching_outside_the_broader_one_does_not_warn(patch: dict) -> None:
    p1 = RULE.validate_python(golden("P1"))
    assert overlap_problems([p1, window(**patch)], CATALOG, INVENTORY) == ([], [])


def test_a_different_condition_is_not_redundant() -> None:
    p3a = RULE.validate_python(golden("P3a"))
    shorter = RULE.validate_python(
        {**golden("P3a"), "clause_id": "P9", "actions": ["db_write"],
         "max_age": {"value": 5, "unit": "minutes"}}
    )  # fmt: skip
    assert overlap_problems([p3a, shorter], CATALOG, INVENTORY) == ([], [])


def test_an_overlap_warning_is_one_short_line_naming_at_most_three_tools() -> None:
    p1 = RULE.validate_python(golden("P1"))  # the freeze rule on all of Write
    _, warnings = overlap_problems([p1, ban(actions=["Write"])], CATALOG, INVENTORY)
    [warning] = warnings
    assert "\n" not in warning.message and len(warning.message) <= 130, warning.message
    assert re.search(r"\(\w+, \w+, \w+ and \d+ more\)", warning.message)
