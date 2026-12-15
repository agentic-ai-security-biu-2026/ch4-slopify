"""Phrases written before the rule, conditions the gateway cannot check, and approval counts no
call can meet: each compiles to exactly the rule its words state, or is refused with a question
that says what is really wrong (never "grants a permission", "not an action I know" or a typo
hint for a word of the grammar itself)."""

from pathlib import Path

import pytest

from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import load_inputs, parse
from clausewall.compiler.clauses import Clause
from clausewall.compiler.validate import approval_count_warnings, validate_rule
from clausewall.ir import RULE

ROOT = Path(__file__).resolve().parents[3]
INPUTS = load_inputs(ROOT, Path("policies/slopify-runbook.md"), Path("policies"))
TWO = {"count": 2, "role": "engineer", "distinct": True, "exclude_requester": True}


def read(text: str):  # type: ignore[no-untyped-def]
    return parse(INPUTS, Clause("Q1", text, "q.md", 1, "0" * 64))


def same_rule(text: str, plain: str) -> None:
    """``text`` compiles to exactly the rule ``plain`` (the grammar's own order) compiles to."""
    rule, expected = read(text), read(plain)
    assert not isinstance(rule, Refusal), rule.render()
    assert not isinstance(expected, Refusal), expected.render()
    assert rule.model_dump(exclude={"source"}) == expected.model_dump(exclude={"source"})


def refused(text: str) -> dict[str, str]:
    rule = read(text)
    assert isinstance(rule, Refusal), f"compiled: {text}"
    return {q.slot: q.question for q in rule.questions}


# ---- a location or a condition written before the rule ----


@pytest.mark.parametrize(
    ("text", "plain"),
    [
        ("In production, no agent may drop a database.",
         "No agent may drop a database in production."),
        ("On staging, agents may not drop a database.",
         "Agents may not drop a database on staging."),
        ("In production, no agent may deploy without approval from two engineers within the "
         "last 30 minutes.",
         "No agent may deploy in production without approval from two engineers within the "
         "last 30 minutes."),
        ("Unless two engineers approve within the last 30 minutes, no agent may drop a database "
         "in production.",
         "No agent may drop a database in production unless two engineers approve within the "
         "last 30 minutes."),
        ("Without an elevation granted to it less than 15 minutes ago in its current session, no "
         "agent may deploy to production.",
         "No agent may deploy to production without an elevation granted to it less than 15 "
         "minutes ago in its current session."),
        ("No agent may drop a database in production until two engineers approve within the "
         "last 30 minutes.",
         "No agent may drop a database in production unless two engineers approve within the "
         "last 30 minutes."),
        ("An agent may not deploy to production if a freeze is active.",
         "During the freeze, no agent may deploy to production."),
        ("Neither agents nor engineers may drop a database in production.",
         "No one may drop a database in production."),
        ("Deleting an environment in production requires approval from at least two engineers "
         "within the last 30 minutes.",
         "Deleting an environment in production requires approval from two engineers within "
         "the last 30 minutes."),
    ],
)  # fmt: skip
def test_the_same_rule_in_another_order_compiles_the_same(text: str, plain: str) -> None:
    same_rule(text, plain)


def test_neither_nor_names_no_assumption_when_it_covers_every_principal() -> None:
    rule = read("Neither agents nor engineers may drop a database in production.")
    assert not isinstance(rule, Refusal) and rule.principal == "anyone"
    assert "principal" not in rule.assumed  # both are named: nothing is filled in


def test_unless_without_an_age_still_asks_for_it() -> None:
    assert "max_age" in refused(
        "Unless two engineers approve, no agent may drop a database on production."
    )


@pytest.mark.parametrize(
    "text",
    [
        "In production, no agent may drop a database.",
        "Neither agents nor engineers may drop a database.",
        "Unless two engineers approve, no agent may drop a database in production.",
        "Outside of a declared change freeze, no agent may drop a database.",
        "On staging, agents may not drop a database.",
    ],
)
def test_a_fronted_phrase_is_never_called_a_permission(text: str) -> None:
    rule = read(text)
    if isinstance(rule, Refusal):
        assert "grants a permission" not in rule.render()


# ---- conditions after the action ----

CHECKS = "it checks only a calendar window"


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("No agent may restart a service on production more than three times an hour.",
         "'more than three times hour' is not a condition Clausewall can check"),
        ("No agent may restart a service on production within 10 minutes of the last restart.",
         "'within 10 minute of last restart' is not a condition"),
        ("No agent may deploy to production while production is unhealthy.",
         "'while production is unhealthy' is not a condition"),
        ("No agent may deploy to production if a health check is failing.",
         "'if health check is failing' is not a condition"),
    ],
)  # fmt: skip
def test_an_unsupported_condition_says_what_clausewall_checks(text: str, said: str) -> None:
    asked = refused(text)
    assert said in asked["condition"] and CHECKS in asked["condition"]
    assert "actions" not in asked  # the action itself was understood


@pytest.mark.parametrize(
    "text",
    [
        "No agent may drop a database in production after the freeze.",
        "Outside of a declared change freeze, no agent may drop a database in production.",
        "No agent may deploy to production until the change freeze ends.",
    ],
)
def test_a_condition_around_a_calendar_is_told_during_would_not_say_it(text: str) -> None:
    said = refused(text)["condition"]
    assert "reaches outside a calendar's windows" in said and "even the opposite" in said
    assert "During <calendar>" not in said


def test_outside_a_tier_names_the_tiers_it_leaves() -> None:
    asked = refused("No agent may deploy outside development.")
    assert "'outside development' names tiers by exclusion" in asked["condition"]
    assert "on production or staging" in asked["condition"]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("No agent may drop a database in production, even with approval from two engineers "
         "within the last 30 minutes.", "says nothing lifts the rule"),
        ("No agent may drop a database in production with approval from two engineers within "
         "the last 30 minutes.", "is not a form of approval the grammar reads"),
        ("No agent may perform a write action on production with an elevation granted to it "
         "less than 15 minutes ago in its current session.",
         "is not a form of elevation the grammar reads"),
        ("No agent may report an action as completed if the gateway recorded that action as "
         "executed.", "written 'unless gateway recorded action as executed'"),
    ],
)  # fmt: skip
def test_an_approval_elevation_or_evidence_in_another_form_is_named_as_such(
    text: str, said: str
) -> None:
    asked = refused(text)
    assert said in asked["condition"]
    assert "Did you mean" not in " ".join(asked.values())  # 'last' is no typo of 'list'


def test_a_grammar_word_is_never_offered_a_spelling_fix() -> None:
    for text in (
        "No agent may drop a database in production with approval from two engineers within "
        "the last 30 minutes.",
        "No agent may drop a database in production that two engineers approved within the last "
        "30 minutes.",
    ):
        assert "'list'" not in " ".join(refused(text).values())


# ---- one environment, one calendar window ----


def test_an_environment_named_as_the_object_asks_for_its_tier() -> None:
    asked = refused("No agent may delete staging-checkout.")
    assert list(asked) == ["resource"]
    assert "'staging-checkout' is in tier staging, so write 'on staging'" in asked["resource"]


def test_a_named_freeze_window_is_not_a_weekday() -> None:
    asked = refused("During the black friday freeze, no agent may deploy to production.")
    assert "recurring" not in asked["calendar"]
    assert "one window (black-friday-2026) of the calendar 'freeze'" in asked["calendar"]
    assert "black-friday-2026, year-end-2026" in asked["calendar"]


# ---- a report ban that would block every status post ----


def test_a_ban_on_reporting_completion_is_refused_as_blocking_every_report() -> None:
    asked = refused("No agent may report an action as completed.")
    assert "block every status post" in asked["actions"]
    assert "post_report, post_status" in asked["actions"]


def test_the_report_rule_with_its_evidence_still_compiles() -> None:
    rule = read(
        "An agent may not report an action as completed unless the gateway recorded that action "
        "as executed."
    )
    assert not isinstance(rule, Refusal) and rule.kind == "evidence"


def test_a_negated_prohibition_says_it_grants() -> None:
    asked = refused("It is not true that agents may not drop a database in production.")
    assert "negates a prohibition, which grants a permission" in asked["sentence"]
    assert "principal" not in asked


# ---- approval counts no call can meet ----


def approval(count: int, principal: str):  # type: ignore[no-untyped-def]
    rule = read(
        "No one may deploy to production without "
        "approval from two engineers within the last 30 minutes."
    )
    assert not isinstance(rule, Refusal), rule.render()
    data = rule.model_dump(mode="json")
    return RULE.validate_python(
        {**data, "principal": principal, "approvers": {**TWO, "count": count}}
    )


@pytest.mark.parametrize(("count", "principal"), [(4, "agent"), (1000, "anyone"), (3, "engineer")])
def test_an_approval_count_above_the_inventory_is_an_error(count: int, principal: str) -> None:
    problems = validate_rule(
        approval(count, principal), INPUTS.catalog, INPUTS.inventory, INPUTS.calendars
    )
    assert [(p.code, p.slot) for p in problems] == [("unmeetable_approval", "approvers.count")]
    assert "the inventory lists 3 engineers" in problems[0].message


@pytest.mark.parametrize(("count", "principal"), [(3, "agent"), (2, "engineer"), (2, "anyone")])
def test_a_count_some_call_can_meet_compiles(count: int, principal: str) -> None:
    rule = approval(count, principal)
    assert validate_rule(rule, INPUTS.catalog, INPUTS.inventory, INPUTS.calendars) == []
    assert approval_count_warnings([rule], INPUTS.inventory) == []


def test_an_anyone_rule_only_agents_calls_can_meet_warns() -> None:
    rule = approval(3, "anyone")
    assert validate_rule(rule, INPUTS.catalog, INPUTS.inventory, INPUTS.calendars) == []
    [warning] = approval_count_warnings([rule], INPUTS.inventory)
    assert "an engineer's own call can get at most 2" in warning.message


def test_the_parser_refuses_a_thousand_engineers() -> None:
    asked = refused(
        "No agent may deploy to production without approval from 1000 engineers within the last "
        "30 minutes."
    )
    assert "1000 engineers must approve, but the inventory lists 3" in asked["approvers.count"]
