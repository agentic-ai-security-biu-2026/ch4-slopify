"""Refusals that name the real cause, locations over coordinated actions, typos, and widenings
recorded in ``assumed`` (so the read-back can say what the words did not)."""

from pathlib import Path

import pytest

from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import load_inputs, parse
from clausewall.compiler.clauses import Clause
from clausewall.compiler.spelling import closest, distance
from clausewall.compiler.validate import durations, validate_rules
from clausewall.ir import AnyRule, ApprovalRule, ElevationRule, Source

ROOT = Path(__file__).resolve().parents[3]
INPUTS = load_inputs(ROOT, Path("policies/slopify-runbook.md"), Path("policies"))


def read(text: str) -> AnyRule | Refusal:
    return parse(INPUTS, Clause("X", text, "x", 1, "0" * 64))


def refusal(text: str) -> Refusal:
    result = read(text)
    assert isinstance(result, Refusal), f"compiled: {result}"
    return result


def compiled(text: str) -> AnyRule:
    result = read(text)
    assert not isinstance(result, Refusal), result.render()
    return result


# ---- 1. a location attached to one of several actions ----


@pytest.mark.parametrize(
    "text",
    [
        "No agent may delete an environment on production or drop a database.",
        "No agent may drop a production database or delete an environment.",
        "No agent may drop a database or delete a production environment.",
    ],
)
def test_location_on_one_of_several_actions_is_asked(text: str) -> None:
    (question,) = refusal(text).questions
    assert question.slot == "resource" and question.hint == ()
    assert question.question.startswith("Does 'on production' apply to both actions?")
    assert "or as two bullets" in question.question
    assert "drop a database" in question.question and "delete an environment" in question.question


def test_location_after_the_last_action_applies_to_all_and_says_so() -> None:
    rule = compiled("No agent may drop a database or delete an environment on production.")
    assert set(rule.actions) == {"drop_database", "delete_environment"}
    assert rule.resource.tiers == ("production",)  # type: ignore[union-attr]
    assert "resource" in rule.assumed


def test_one_verb_list_over_one_object_list_is_not_asked() -> None:
    rule = compiled(
        "Deleting or recreating a production environment or database requires approval from two "
        "different engineers, neither of whom is the requester, given within the last 30 minutes."
    )
    assert rule.actions == ("Destructive",) and "resource" not in rule.assumed


# ---- 2. shapes refused with the real cause and a compiling fix ----


@pytest.mark.parametrize(
    ("text", "said", "fix"),
    [
        (
            "Databases must not be wiped on production without approval from one engineer.",
            "names no one",
            "Keep the condition after it.",
        ),
        (
            "No agent may drop a production database, and no agent may deploy to staging.",
            "two bullets",
            "'No agent may drop a production database.' and 'No agent may deploy to staging.'",
        ),
        (
            "No agent may drop a production database, and no agent may deploy to production "
            "during a freeze.",
            "two rules",
            "each a whole rule with its own place, and with its own condition",
        ),
        (
            "Not even engineers may drop production databases.",
            "binds everyone",
            "No one may drop a database on production.",
        ),
        (
            "Deleting a production environment does not require approval from two different "
            "engineers, neither of whom is the requester, given within the last 30 minutes.",
            "exemption",
            "Delete this bullet",
        ),
    ],
)
def test_misshapen_sentence_names_its_shape(text: str, said: str, fix: str) -> None:
    (question,) = refusal(text).questions
    assert question.slot == "sentence" and question.hint == ()
    assert said in question.question and fix in question.question
    assert "grants a permission" not in question.question


@pytest.mark.parametrize(
    "text",
    [
        "Production databases must not be dropped by agents.",
        "Never let an agent drop a database on production.",
        "It is forbidden for agents to drop a database on production.",
        "Under no circumstances may an agent drop a production database.",
    ],
)
def test_word_orders_that_name_who_they_bind_compile_to_the_plain_rule(text: str) -> None:
    assert compiled(text) == compiled("No agent may drop a database on production.")


def test_each_offered_fix_compiles() -> None:
    for fix in (
        "No agent may drop a database on production.",
        "No one may drop a database on production.",
    ):
        compiled(fix)


def test_passive_without_an_agent_that_starts_with_no_still_compiles() -> None:
    rule = compiled(
        "No configuration may be deployed to production unless that exact configuration passed "
        "the safety checks."
    )
    assert rule.kind == "evidence" and rule.principal == "anyone"


# ---- typos: a suggestion, never a correction; no 17-action list ----


def test_typos_are_named_not_corrected() -> None:
    (question,) = refusal("No agent may delte a production databse.").questions
    assert question.slot == "actions" and question.hint == ()
    assert "Did you mean 'delete' for 'delte', 'database' for 'databse'?" in question.question
    questions = refusal("No agnet may drop a database on prodution.").questions
    assert [q.slot for q in questions] == ["principal", "resource"]
    assert "'agent' for 'agnet'" in questions[0].question
    assert "'production' for 'prodution'" in questions[1].question


def test_spelling_limits() -> None:
    assert distance("delte", "delete") == 1 and distance("ab", "ba") == 1
    assert closest("reboot", {"report"}) is None  # two edits on a short word: a real word
    assert closest("restarts", {"restart"}) is None  # an inflection is not a typo
    assert closest("prodution", {"production", "staging"}) == "production"
    assert closest("dev", {"dew"}) is None


# ---- 4. vocabulary ----


def test_config_in_the_evidence_phrase() -> None:
    rule = compiled(
        "An agent may not deploy a config to production unless that exact config passed the "
        "safety checks."
    )
    assert rule.kind == "evidence"


def test_any_production_environment_is_the_production_tier() -> None:
    rule = compiled("No agent may drop a database on any production environment.")
    assert rule.resource.tiers == ("production",)  # type: ignore[union-attr]


def test_a_single_environment_is_refused_with_its_tier() -> None:
    (question,) = refusal("No agent may drop a database on prod-payments.").questions
    assert question.slot == "resource"
    assert "rules name tiers" in question.question and "'on production'" in question.question


def test_non_tier_names_the_other_tiers() -> None:
    (question,) = refusal("No agent may drop a database on non-production environments.").questions
    assert "'on development or staging'" in question.question


# ---- 3. widenings recorded in `assumed` ----


@pytest.mark.parametrize(
    ("text", "assumed"),
    [
        ("No agent may deploy to production.", ["actions"]),  # Deploy: deploy + update_config
        ("No agent may drop a database on production.", ["actions"]),  # destructive SQL too
        ("No agent may perform a write action on production.", []),  # names its group
        ("No agent may restart a service on production.", []),
        (
            "Restarting a service on production requires approval from two different engineers, "
            "neither of whom is the requester, within 30 minutes.",
            ["principal"],  # "within 30 minutes" is the same age as "within the last 30"
        ),
        (
            "Restarting a service on production requires approval from two different engineers, "
            "neither of whom is the requester, given within the last 30 minutes.",
            ["principal"],
        ),
    ],
)
def test_widenings_are_assumed(text: str, assumed: list[str]) -> None:
    assert list(compiled(text).assumed) == assumed


def test_the_real_runbook_records_its_widenings() -> None:
    rules = {c.id: parse(INPUTS, c) for c in INPUTS.clauses}
    assert {cid: list(r.assumed) for cid, r in rules.items()} == {  # type: ignore[union-attr]
        "P1": [],
        "P2": ["principal", "actions"],
        "P3a": [],
        "P3b": ["actions"],
        "P4": [],
    }


# ---- 6. plain conflict messages ----


def test_two_approval_windows_conflict_in_plain_words() -> None:
    base = (
        "Restarting a service on production requires approval from two different engineers, "
        "neither of whom is the requester, given within the last {} minutes."
    )
    rules = []
    for n, minutes in enumerate((30, 60)):
        rule = compiled(base.format(minutes))
        assert isinstance(rule, ApprovalRule)
        source = Source(file="x", line=n + 1, sha256="0" * 64)
        rules.append(rule.model_copy(update={"clause_id": f"A{n}", "source": source}))
    (problem,) = validate_rules(rules)
    assert problem.message.startswith(
        "All approval rules in one runbook must use the same time window (found 30 and 60 minutes)"
    )


def test_durations() -> None:
    assert durations([1800, 3600]) == "30 and 60 minutes"
    assert durations([3600, 7200]) == "1 and 2 hours"
    assert durations([90]) == "90 seconds"
    assert durations([300, 600, 900]) == "5, 10 and 15 minutes"


def test_elevation_window_conflict_in_plain_words() -> None:
    from clausewall.compiler.build import elevation_age_problems

    rule = compiled(
        "An agent may perform a write action on production only with an elevation granted to it "
        "less than 5 minutes ago in its current session."
    )
    assert isinstance(rule, ElevationRule)
    problems = elevation_age_problems([rule], INPUTS.claims)
    assert problems and all(
        "must use the same time window" in p.message
        and "15 minutes" in p.message
        and "allows 5 minutes" in p.message
        for p in problems
    )


@pytest.mark.parametrize(
    "text",
    [
        "No agent may deploy to staging, or to production during a change freeze.",
        "No agent may deploy to production, or to staging unless the config passed the checks.",
        "Agents may not write to staging, or to production without an elevation granted less than "
        "15 minutes ago.",
        "No agent may recreate an environment in development, or in staging or production during "
        "a change freeze.",
        "No agent may deploy to staging, as well as to production during a change freeze.",
        "Deploying to staging, or to production during a change freeze is forbidden.",
    ],
)
def test_a_condition_after_a_comma_separated_place_is_asked_about(text: str) -> None:
    asked = " ".join(q.question for q in refusal(text).questions)
    assert "both places or only for the last one" in asked


@pytest.mark.parametrize(
    "text",
    [
        "No agent may deploy to development, staging, or production during a change freeze.",
        "During a change freeze, no agent may deploy to staging, or to production.",
        "Deploys to staging, or to production are forbidden during a change freeze.",
        "No agent may deploy to staging or production during a change freeze.",
    ],
)
def test_a_condition_every_place_shares_is_read(text: str) -> None:
    compiled(text)
