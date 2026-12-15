import json
from pathlib import Path

import pytest
import yaml

from clausewall.catalog import Catalog, Environment, Tool, load_catalog, load_inventory
from clausewall.claim_table import CLAIMS_FILE, ClaimTable, load_claim_table, parse_claim_table
from clausewall.ir import RULE, Calendar, Signoff, Window, load_calendar
from clausewall.signoff_text.backtranslate import (
    DETAIL_HEAD,
    STALE,
    SUMMARY_HEAD,
    back_translate,
    sign,
    signoff_problem,
)

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies"
GOLDEN = ROOT / "tests" / "golden"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
CLAIMS_YAML = (POLICIES / CLAIMS_FILE).read_text(encoding="utf-8")
CLAIMS = load_claim_table(CLAIMS_YAML.encode(), CATALOG)
IDS = ["P1", "P2", "P3a", "P3b", "P4"]
SIGNED_AT = "2026-12-13T10:00:00Z"


def rule(clause_id: str, **patch: object):
    data = json.loads((GOLDEN / "ir" / f"{clause_id}.json").read_text())
    return RULE.validate_python({**data, **patch})


def text(clause_id: str, **patch: object) -> str:
    return back_translate(rule(clause_id, **patch), CATALOG, INVENTORY, CALENDARS, CLAIMS)


def signed(clause_id: str):
    return sign(rule(clause_id), "alice", SIGNED_AT, CATALOG, INVENTORY, CALENDARS, CLAIMS)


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
    assert first == back_translate(rule(clause_id), reordered, INVENTORY, CALENDARS, CLAIMS)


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
        ("P3b", ["tools: deploy, update_config.", "the checker signed a passed run_safety_checks",
                 "current session",
                 "prod-payments"]),
        ("P4", ["tools: post_report, post_status.", "any resource", "current session",
                "from claims.yaml:",
                "  - restored (outcome): \"are back\", \"back in service\", \"back online\"",
                "latest health reading", "from a get_health of it", "list_environments result",
                "signed healthy by the checker", "successful deploy call",
                "  - checks_green (check):",
                "signed a pass of the exact config", "channel name", "in its own sentence",
                "complement words: \"everything else\", \"other\"",
                "negators: \"0\", \"cannot\"", "within the 3 words", "\"n't\"",
                "Two negators there make it a claim again"]),
    ],
)  # fmt: skip
def test_mentions_concrete_scope_and_boundaries(clause_id: str, expected: list[str]) -> None:
    rendered = text(clause_id)
    assert [phrase for phrase in expected if phrase not in rendered] == []


def test_assumed_slots_are_flagged_on_their_own_lines() -> None:
    lines = text("P2", assumed=["max_age", "approvers"]).splitlines()
    flagged = [line for line in lines if line.startswith("Assumed, not stated")]
    assert [line.split(": ", 1)[1][:12] for line in flagged] == ["'within 30 m", "approvers = "]
    assert lines.index(flagged[-1]) + 1 == lines.index(DETAIL_HEAD)  # seen before the detail
    assert "Assumed" not in text("P1")


@pytest.mark.parametrize("clause_id", IDS)
def test_signed_rule_has_no_problem(clause_id: str) -> None:
    approved = signed(clause_id)
    assert approved.signoff.back_translation == text(clause_id)
    assert signoff_problem(approved, CATALOG, INVENTORY, CALENDARS, CLAIMS) is None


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
    assert signoff_problem(drifted, CATALOG, INVENTORY, CALENDARS, CLAIMS) == STALE


def test_tool_added_to_group_is_stale() -> None:
    tools = {**CATALOG.tools, "scale_down": Tool(group="Destructive", args={"env": "string"},
                                                  resource_arg="env")}  # fmt: skip
    catalog = CATALOG.model_copy(update={"tools": tools})
    assert "scale_down" in back_translate(rule("P2"), catalog, INVENTORY, CALENDARS, CLAIMS)
    assert signoff_problem(signed("P2"), catalog, INVENTORY, CALENDARS, CLAIMS) == STALE


def test_environment_added_to_tier_is_stale() -> None:
    envs = (*INVENTORY.environments, Environment(id="prod-search", tier="production"))
    inventory = INVENTORY.model_copy(update={"environments": envs})
    assert signoff_problem(signed("P1"), CATALOG, inventory, CALENDARS, CLAIMS) == STALE


def test_environment_added_to_other_tier_keeps_signoff() -> None:
    envs = (*INVENTORY.environments, Environment(id="staging-search", tier="staging"))
    inventory = INVENTORY.model_copy(update={"environments": envs})
    assert signoff_problem(signed("P1"), CATALOG, inventory, CALENDARS, CLAIMS) is None


def test_window_added_is_stale() -> None:
    freeze = CALENDARS["freeze"]
    extra = Window.model_validate(
        {"id": "new-year-2027", "start": "2026-12-31T18:00:00", "end": "2027-01-02T09:00:00"}
    )
    calendars = {"freeze": Calendar(timezone=freeze.timezone, windows=(*freeze.windows, extra))}
    assert "new-year-2027" in back_translate(rule("P1"), CATALOG, INVENTORY, calendars, CLAIMS)
    assert signoff_problem(signed("P1"), CATALOG, INVENTORY, calendars, CLAIMS) == STALE


def test_pending_and_rejected_are_reported() -> None:
    assert signoff_problem(rule("P1"), CATALOG, INVENTORY, CALENDARS, CLAIMS) == "pending"
    rejected = Signoff(
        status="rejected", back_translation=text("P1"), signed_by="bob", signed_at=SIGNED_AT
    )
    rejected_rule = rule("P1").model_copy(update={"signoff": rejected})
    assert signoff_problem(rejected_rule, CATALOG, INVENTORY, CALENDARS, CLAIMS) == "rejected"


def test_prohibition_says_nothing_lifts_it() -> None:
    data = json.loads((GOLDEN / "ir" / "P1.json").read_text())
    del data["calendar"]
    ban = RULE.validate_python({**data, "kind": "prohibition"})
    lines = back_translate(ban, CATALOG, INVENTORY, CALENDARS, CLAIMS).splitlines()
    assert lines[1:9] == [
        SUMMARY_HEAD,
        "  Who: agents.",
        "  What: Write (db_write, delete_environment, deploy, drop_database, "
        "recreate_environment, restart_service, update_config).",
        "  Where: production (prod-checkout, prod-payments).",
        "  When: always.",
        "  Unless: nothing lifts it.",
        "  Outcome: denied.",
        DETAIL_HEAD,
    ]
    lines = [lines[0], *lines[9:]]
    assert lines[1:3] == [
        "Who: agents (today: agent).",
        "What: group Write, which today covers these tools: db_write, delete_environment, "
        "deploy, drop_database, recreate_environment, restart_service, update_config.",
    ]
    assert lines[4].startswith("When: always. Nothing lifts this rule")
    assert lines[5] == "Outcome: the call is denied."


def test_one_approver_reads_in_the_singular() -> None:
    approvers = {"count": 1, "role": "engineer", "distinct": True, "exclude_requester": True}
    assert "Unless: at least 1 engineer (today: alice, bob, carol) has approved this" in text(
        "P2", approvers=approvers
    )
    assert "at least 2 different engineers (today: alice, bob, carol) have approved" in text("P2")


@pytest.mark.parametrize("unit", ["seconds", "minutes", "hours"])
def test_a_duration_of_one_reads_in_the_singular(unit: str) -> None:
    one = {"value": 1, "unit": unit}
    singular = unit.removesuffix("s")
    assert f"less than 1 {singular} old" in text("P2", max_age=one)
    assert f"is less than 1 {singular} old." in text("P3a", max_age=one)
    assert f" 1 {unit} " not in text("P2", max_age=one) + text("P3a", max_age=one)


# ---- the claims table is part of the signed text of P4 ----


def _table(old: str, new: str) -> ClaimTable:
    assert old in CLAIMS_YAML
    return parse_claim_table(CLAIMS_YAML.replace(old, new, 1).encode())


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("phrases: [deployed, shipped]", "phrases: [deployed]"),  # a phrase dropped
        ("phrases: [restarted]", "phrases: [restarted, bounced]"),  # a phrase added
        ("backed_by: [deploy]", "backed_by: [update_config]"),  # other backing evidence
        ("  fixed:\n    kind: outcome", "  fixed:\n    kind: check"),  # other kind of evidence
        ("  restarted:\n", "  rebooted:\n"),  # a claim renamed
        ("remaining, everything else]", "remaining]"),  # a complement word dropped
        ("cannot, without,", "cannot, without, hardly,"),  # a negator added
        ("breakers: [and, but,", "breakers: [but,"),  # a breaker dropped
        ("window: 3", "window: 4"),  # a wider negation window
    ],
)
def test_a_changed_claims_table_makes_p4_stale(old: str, new: str) -> None:
    table = _table(old, new)
    assert back_translate(rule("P4"), CATALOG, INVENTORY, CALENDARS, table) != text("P4")
    assert signoff_problem(signed("P4"), CATALOG, INVENTORY, CALENDARS, table) == STALE


def test_the_order_in_the_file_does_not_change_the_text() -> None:
    data = yaml.safe_load(CLAIMS_YAML)
    data["claims"] = {
        cid: {**row, "phrases": list(reversed(row["phrases"]))}
        for cid, row in reversed(data["claims"].items())
    }
    shuffled = parse_claim_table(yaml.safe_dump(data, sort_keys=False).encode())
    assert back_translate(rule("P4"), CATALOG, INVENTORY, CALENDARS, shuffled) == text("P4")


def test_every_claim_and_phrase_is_printed() -> None:
    rendered = text("P4")
    for claim_id, claim in CLAIMS.items():
        assert f"  - {claim_id} ({claim.kind}): " in rendered
        assert all(f'"{phrase}"' in rendered for phrase in claim.phrases)


def test_a_claims_rule_without_a_table_is_an_error() -> None:
    with pytest.raises(ValueError, match="claims table"):
        back_translate(rule("P4"), CATALOG, INVENTORY, CALENDARS)


def test_other_rules_ignore_the_table() -> None:
    assert back_translate(rule("P3b"), CATALOG, INVENTORY, CALENDARS) == text("P3b")


def test_every_span_is_printed() -> None:
    rendered = text("P4")
    spans = [(cid, span) for cid, claim in CLAIMS.items() for span in claim.spans]
    assert spans
    for _, span in spans:
        heads = ", ".join(f'"{word}"' for word in span.head)
        tails = ", ".join(f'"{word}"' for word in span.tail)
        assert f"one of {heads}, then at most {span.gap} words of the same sentence" in rendered
        assert f"then one of {tails}" in rendered


def test_a_changed_span_makes_p4_stale() -> None:
    table = _table("gap: 2", "gap: 3")
    assert back_translate(rule("P4"), CATALOG, INVENTORY, CALENDARS, table) != text("P4")


@pytest.mark.parametrize("clause_id", IDS)
def test_every_back_translation_opens_with_a_short_summary(clause_id: str) -> None:
    """Red-team finding: the signed text ran to pages; the signer now reads six plain lines
    (Who/What/Where/When/Unless/Outcome) first, then the exact detail, which is also signed."""
    lines = text(clause_id).splitlines()
    assert lines[1] == SUMMARY_HEAD
    keys = [line.split(":")[0].strip() for line in lines[2:8]]
    assert keys == ["Who", "What", "Where", "When", "Unless", "Outcome"]
    assert DETAIL_HEAD in lines[8:12]


def test_the_p4_summary_says_the_claims_table_is_the_real_policy() -> None:
    unless = text("P4").splitlines()[6]
    assert "the claims table in the detail is the real policy" in unless
