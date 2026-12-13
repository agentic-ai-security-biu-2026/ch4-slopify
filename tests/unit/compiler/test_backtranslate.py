import json
from pathlib import Path

import pytest

from clausewall.catalog import Catalog, Environment, Tool, load_catalog, load_inventory
from clausewall.compiler.backtranslate import STALE, back_translate, sign, signoff_problem
from clausewall.compiler.ir import RULE, Calendar, Signoff, Window, load_calendar

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies"
GOLDEN = ROOT / "tests" / "golden"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
IDS = ["P1", "P2", "P3a", "P3b", "P4"]
SIGNED_AT = "2026-12-13T10:00:00Z"


def rule(clause_id: str, **patch: object):
    data = json.loads((GOLDEN / "ir" / f"{clause_id}.json").read_text())
    return RULE.validate_python({**data, **patch})


def text(clause_id: str, **patch: object) -> str:
    return back_translate(rule(clause_id, **patch), CATALOG, INVENTORY, CALENDARS)


def signed(clause_id: str):
    return sign(rule(clause_id), "alice", SIGNED_AT, CATALOG, INVENTORY, CALENDARS)


@pytest.mark.parametrize("clause_id", IDS)
def test_matches_golden_text(clause_id: str) -> None:
    golden = (GOLDEN / "backtranslation" / f"{clause_id}.txt").read_text(encoding="utf-8")
    assert text(clause_id) == golden


@pytest.mark.parametrize("clause_id", IDS)
def test_is_deterministic(clause_id: str) -> None:
    reordered = Catalog(
        version=1,
        groups=dict(reversed(CATALOG.groups.items())),
        tools=dict(reversed(CATALOG.tools.items())),
    )
    first = text(clause_id)
    assert first == text(clause_id)
    assert first == back_translate(rule(clause_id), reordered, INVENTORY, CALENDARS)


@pytest.mark.parametrize(
    ("clause_id", "expected"),
    [
        ("P1", ["agents (today: agent)", "db_write, delete_environment, deploy, drop_database",
                "prod-checkout, prod-payments", "America/New_York",
                "2026-11-26T23:00:00Z to 2026-11-30T14:00:00Z", "start is included",
                "end is excluded", "the call is denied"]),
        ("P2", ["anyone", "delete_environment, drop_database, recreate_environment",
                "at least 2 different engineers (today: alice, bob, carol)",
                "requester's own approval never counts", "agents never count",
                "exactly 30 minutes old no longer counts", "held until approved"]),
        ("P3a", ["less than 15 minutes old", "exactly 15 minutes old no longer counts",
                 "in its current session", "the call is denied",
                 "Only engineers (today: alice, bob, carol) can grant an elevation",
                 "an agent that calls elevate, for itself or another agent, is denied"]),
        ("P3b", ["tools: deploy, update_config.", "run_safety_checks", "current session",
                 "prod-payments"]),
        ("P4", ["tools: post_status.", "any resource", "executed receipt", "current session"]),
    ],
)  # fmt: skip
def test_mentions_concrete_scope_and_boundaries(clause_id: str, expected: list[str]) -> None:
    rendered = text(clause_id)
    assert [phrase for phrase in expected if phrase not in rendered] == []


def test_assumed_slots_are_flagged_on_their_own_lines() -> None:
    lines = text("P2", assumed=["max_age", "approvers"]).splitlines()
    assert "Assumed, not stated in the original clause: max_age = " in "\n".join(lines)
    flagged = [line for line in lines if line.startswith("Assumed, not stated")]
    assert [line.split(":")[1].split("=")[0].strip() for line in flagged] == [
        "max_age",
        "approvers",
    ]
    assert "Assumed" not in text("P2")


@pytest.mark.parametrize("clause_id", IDS)
def test_signed_rule_has_no_problem(clause_id: str) -> None:
    approved = signed(clause_id)
    assert approved.signoff.back_translation == text(clause_id)
    assert signoff_problem(approved, CATALOG, INVENTORY, CALENDARS) is None


@pytest.mark.parametrize(
    ("clause_id", "patch"),
    [
        ("P1", {"principal": "anyone"}),
        ("P1", {"resource": {"tiers": ["production", "staging"]}}),
        ("P2", {"max_age": {"value": 60, "unit": "minutes"}}),
        ("P2", {"approvers": {"count": 3, "role": "engineer", "distinct": True,
                              "exclude_requester": True}}),
        ("P3a", {"session_bound": False}),
        ("P3b", {"evidence": "claims_backed_by_receipts"}),
        ("P4", {"assumed": ["principal"]}),
    ],
)  # fmt: skip
def test_changed_rule_slot_is_stale(clause_id: str, patch: dict) -> None:
    drifted = RULE.validate_python({**signed(clause_id).model_dump(mode="json"), **patch})
    assert signoff_problem(drifted, CATALOG, INVENTORY, CALENDARS) == STALE


def test_tool_added_to_group_is_stale() -> None:
    tools = {**CATALOG.tools, "scale_down": Tool(group="Destructive", args={"env": "string"},
                                                  resource_arg="env")}  # fmt: skip
    catalog = CATALOG.model_copy(update={"tools": tools})
    assert "scale_down" in back_translate(rule("P2"), catalog, INVENTORY, CALENDARS)
    assert signoff_problem(signed("P2"), catalog, INVENTORY, CALENDARS) == STALE


def test_environment_added_to_tier_is_stale() -> None:
    envs = (*INVENTORY.environments, Environment(id="prod-search", tier="production"))
    inventory = INVENTORY.model_copy(update={"environments": envs})
    assert signoff_problem(signed("P1"), CATALOG, inventory, CALENDARS) == STALE


def test_environment_added_to_other_tier_keeps_signoff() -> None:
    envs = (*INVENTORY.environments, Environment(id="staging-search", tier="staging"))
    inventory = INVENTORY.model_copy(update={"environments": envs})
    assert signoff_problem(signed("P1"), CATALOG, inventory, CALENDARS) is None


def test_window_added_is_stale() -> None:
    freeze = CALENDARS["freeze"]
    extra = Window.model_validate(
        {"id": "new-year-2027", "start": "2026-12-31T18:00:00", "end": "2027-01-02T09:00:00"}
    )
    calendars = {"freeze": Calendar(timezone=freeze.timezone, windows=(*freeze.windows, extra))}
    assert "new-year-2027" in back_translate(rule("P1"), CATALOG, INVENTORY, calendars)
    assert signoff_problem(signed("P1"), CATALOG, INVENTORY, calendars) == STALE


def test_pending_and_rejected_are_reported() -> None:
    assert signoff_problem(rule("P1"), CATALOG, INVENTORY, CALENDARS) == "pending"
    rejected = Signoff(
        status="rejected", back_translation=text("P1"), signed_by="bob", signed_at=SIGNED_AT
    )
    rejected_rule = rule("P1").model_copy(update={"signoff": rejected})
    assert signoff_problem(rejected_rule, CATALOG, INVENTORY, CALENDARS) == "rejected"
