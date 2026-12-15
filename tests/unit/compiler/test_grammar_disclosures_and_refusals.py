"""No silent reading, every widening disclosed, refusals that name the real cause.

Each test pins one sentence a skeptical reviewer ran: a wrong meaning that must now be refused, an
assumption the read-back must now state, or a refusal whose message misled (or a sentence that
must now compile to the form it unambiguously means).
"""

from pathlib import Path

import pytest

from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import load_inputs, parse
from clausewall.compiler.clauses import Clause
from clausewall.compiler.validate import overlap_problems, validate_rule
from clausewall.ir import AnyRule
from clausewall.signoff_text.backtranslate import ASSUMED_HEAD, back_translate

ROOT = Path(__file__).resolve().parents[3]
INPUTS = load_inputs(ROOT, Path("policies/slopify-runbook.md"), Path("policies"))


def _parse(text: str) -> AnyRule | Refusal:
    return parse(INPUTS, Clause("R8", text, "r8.md", 1, "0" * 64))


def compiled(text: str) -> AnyRule:
    rule = _parse(text)
    assert not isinstance(rule, Refusal), rule.render()
    return rule


def refused(text: str) -> str:
    result = _parse(text)
    assert isinstance(result, Refusal), f"compiled: {result}"
    return result.render()


def read_back(rule: AnyRule) -> str:
    return back_translate(rule, INPUTS.catalog, INPUTS.inventory, INPUTS.calendars, None)


def assumed_lines(rule: AnyRule) -> list[str]:
    return [line for line in read_back(rule).splitlines() if line.startswith(ASSUMED_HEAD)]


# ---- 1. a wrong meaning: two tiers with no conjunction ----


@pytest.mark.parametrize(
    "text",
    [
        "No agent may deploy to production staging.",
        "No agent may drop a production staging database.",
        "No agent may restart a service on staging development.",
    ],
)
def test_two_tiers_with_no_conjunction_are_refused_never_read_as_a_list(text: str) -> None:
    out = refused(text)
    assert "[resource]" in out and "Join tiers with 'or'" in out


def test_a_preposition_repeated_after_or_is_still_one_tier_list() -> None:
    rule = compiled("No agent may deploy to production or to staging.")
    assert rule == compiled("No agent may deploy to production or staging.")
    out = refused("No agent may deploy to production or to pre-prod.")
    assert "'pre-prod' is not an environment tier I know" in out


# ---- 2. undisclosed assumptions ----


def test_an_imperative_discloses_that_it_binds_anyone() -> None:
    rule = compiled("Never deploy to production during a change freeze.")
    assert rule.principal == "anyone" and "principal" in rule.assumed
    assert any("Who = anyone" in line for line in assumed_lines(rule))


@pytest.mark.parametrize(
    "text",
    [
        "Agents must not drop a database in every environment.",
        "No agent may restart a service in all environments.",
        "No agent may drop dbs in any env.",
    ],
)
def test_every_environment_read_as_anywhere_is_disclosed(text: str) -> None:
    rule = compiled(text)
    assert rule.resource == "any" and "resource" in rule.assumed
    assert any("the platform itself" in line for line in assumed_lines(rule))


def test_anywhere_said_outright_is_not_an_assumption() -> None:
    rule = compiled("No agent may restart a service anywhere.")
    assert rule.resource == "any" and "resource" not in rule.assumed


def test_it_passed_the_safety_checks_discloses_which_config() -> None:
    rule = compiled(
        "No configuration may be deployed to production unless it passed the safety checks."
    )
    assert "evidence" in rule.assumed
    assert any("that exact config" in line for line in assumed_lines(rule))
    stated = compiled(
        "No configuration may be deployed to production unless that exact configuration "
        "passed the safety checks."
    )
    assert "evidence" not in stated.assumed  # the real runbook's P3b: nothing assumed


# ---- 3. compiled when unambiguous ----


def test_a_passive_approval_obligation_compiles_to_the_approval_shape() -> None:
    rule = compiled("Production deploys must be approved by two engineers within 30 minutes.")
    canonical = compiled(
        "Deploying to production requires approval from two different engineers, neither of "
        "whom is the requester, given within the last 30 minutes."
    )
    assert rule.kind == "approval" and rule.principal == "anyone"
    assert rule.model_copy(update={"assumed": canonical.assumed}) == canonical
    assert {"principal", "approvers"} <= set(rule.assumed)


def test_a_passive_elevation_permission_compiles_to_the_elevation_shape() -> None:
    rule = compiled(
        "Services in production may be restarted by agents only with an elevation granted to "
        "it less than 15 minutes ago in its current session."
    )
    assert rule == compiled(
        "An agent may restart a service in production only with an elevation granted to it "
        "less than 15 minutes ago in its current session."
    )


def test_at_no_time_is_a_prohibition_not_a_permission() -> None:
    assert compiled("At no time may an agent deploy to production.") == compiled(
        "No agent may deploy to production."
    )


@pytest.mark.parametrize(
    "text",
    [
        "No agent or engineer may deploy to production.",
        "No agents and no engineers may deploy to production.",
        "No one, including engineers, may deploy to production.",
        "Neither agents nor engineers may deploy to production.",
    ],
)
def test_naming_both_principals_is_anyone_however_it_is_said(text: str) -> None:
    assert compiled(text) == compiled("No one may deploy to production.")


def test_a_pair_with_an_unknown_principal_is_still_refused() -> None:
    assert "[principal]" in refused("No agent or contractor may deploy to production.")


@pytest.mark.parametrize(
    "text",
    [
        "No configuration may be deployed to production unless the safety checks passed.",
        "Configurations must pass the safety checks before they are deployed to production.",
    ],
)
def test_the_safety_checks_in_other_words_compile_to_p3b_with_the_assumption(text: str) -> None:
    rule = compiled(text)
    p3b = compiled(
        "No configuration may be deployed to production unless it passed the safety checks."
    )
    assert rule == p3b and "evidence" in rule.assumed


# ---- 3. refusals that say what is really wrong ----


@pytest.mark.parametrize(
    "text",
    [
        "No agent may deploy twice.",
        "No agent may deploy to production again.",
        "No agent may deploy to production yet.",
        "No agent may deploy to production anymore.",
        "No agent may deploy to production on 2026-12-25.",
        "No agent may deploy to production for the next 30 minutes.",
        "No agent may deploy to production in the first week of January.",
        "No agent may deploy for 30 minutes after a deploy.",
        "No agent may deploy twice within 10 minutes.",
    ],
)
def test_time_words_are_refused_as_time_not_as_unknown_actions(text: str) -> None:
    out = refused(text)
    assert "Clausewall checks time only as a declared calendar window" in out
    assert "not an action I know" not in out


def test_a_time_before_a_calendar_is_not_offered_the_calendar_form() -> None:
    out = refused("No agent may deploy to production 15 minutes before a change freeze.")
    assert "reaches outside a calendar's windows" in out and "not an action I know" not in out


def test_when_the_rule_holds_said_in_a_second_sentence() -> None:
    out = refused("No agent may deploy to production. This applies during a change freeze.")
    assert "Clausewall checks time only as a declared calendar window" in out


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("No agent may deploy anywhere other than development.", "names environments"),
        ("No agent may deploy to an environment that is not in development.", "names environ"),
        ("No agent may perform a write action on production other than deploy.", "Name the act"),
    ],
)
def test_an_exclusion_is_refused_as_one(text: str, said: str) -> None:
    out = refused(text)
    assert "by exclusion" in out and said in out and "not an action I know" not in out


def test_an_old_approval_is_a_waiting_period_not_unknown_evidence() -> None:
    for text in (
        "No agent may deploy to production unless an engineer approved it more than 10 "
        "minutes ago.",
        "An agent may write to production only if it was elevated more than 5 minutes ago.",
    ):
        out = refused(text)
        assert "waiting period" in out and "safety checks" not in out


def test_an_elevation_as_evidence_points_to_the_elevation_form() -> None:
    out = refused(
        "No agent may deploy to production unless it was elevated less than 5 minutes ago."
    )
    assert "only with an elevation granted to it less than 5 minutes ago" in out
    assert "not evidence the gateway records" not in out


def test_approvals_expiring_is_not_called_an_elevation() -> None:
    for text in (
        "Approvals expire after 30 minutes.",
        "Two engineers must approve any destructive action in production; approvals expire "
        "after 30 minutes.",
    ):
        out = refused(text)
        assert "approval's lifetime" in out and "Only elevations" not in out


def test_elevations_expiring_asks_what_needs_one() -> None:
    assert "Which actions require a fresh elevation" in refused(
        "Elevations expire after 15 minutes."
    )


def test_some_environments_asks_which_not_how_many_approvals() -> None:
    out = refused("No agent may deploy to some environments.")
    assert "[resource]" in out and "approvals" not in out


@pytest.mark.parametrize(
    "text",
    [
        "No agent may drop a database; engineers may.",
        "No agent may deploy to production, but engineers may.",
        "No agent may deploy to production but may deploy to staging.",
    ],
)
def test_a_trailing_permission_is_named_as_one(text: str) -> None:
    assert "states a rule and then a permission" in refused(text)


def test_a_trailing_approval_points_to_the_approval_form() -> None:
    out = refused("No agent may drop a database. But two engineers may approve it.")
    assert "then a permission" in out and "without approval from <N> different engineers" in out


def test_zero_and_0_approvers_are_refused_alike() -> None:
    tail = " engineers within the last 30 minutes."
    words = refused("Deploying to production requires approval from zero" + tail)
    digits = refused("Deploying to production requires approval from 0" + tail)
    assert words.split("refused:", 1)[1].split("\n", 1)[1] == digits.split("\n", 1)[1]
    assert "must be positive" in words


def test_running_the_safety_checks_points_to_the_evidence_form() -> None:
    for text in (
        "Agents must run the safety checks before deploying to production.",
        "No agent may deploy to production without first running the safety checks.",
    ):
        assert "unless that exact configuration passed the safety checks" in refused(text)


def test_a_passive_permission_with_an_unknown_principal_is_not_called_a_grant() -> None:
    out = refused(
        "Services in production may be restarted by contractors only with an elevation "
        "granted to it less than 15 minutes ago in its current session."
    )
    assert "passive permission with a condition" in out


# ---- 5. the splits change nothing ----


def test_validate_and_overlaps_still_report_as_before() -> None:
    ban = compiled("No agent may drop a database on production.")
    gate = compiled(
        "Dropping a production database requires approval from two different engineers, "
        "neither of whom is the requester, given within the last 30 minutes."
    )
    gate = gate.model_copy(update={"clause_id": "R9"})
    assert validate_rule(gate, INPUTS.catalog, INPUTS.inventory, INPUTS.calendars) == []
    blocking, warned = overlap_problems([ban, gate], INPUTS.catalog, INPUTS.inventory)
    assert [p.code for p in blocking] == ["unreachable_rule"] and warned == []
    partial = compiled("No agent may restart a service on production.")
    restart = compiled(
        "Restarting a service on production or staging requires approval from two different "
        "engineers, neither of whom "
        "is the requester, given within the last 30 minutes."
    ).model_copy(update={"clause_id": "R9"})
    blocking, warned = overlap_problems([partial, restart], INPUTS.catalog, INPUTS.inventory)
    assert blocking == [] and [p.code for p in warned] == ["overlapping_rule"]
    assert "some calls" in warned[0].message
