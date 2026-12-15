"""'may not ... all' and 'may not ... and ...': each, or only together? Asked, never picked."""

import pytest


@pytest.mark.parametrize(
    "text",
    [
        "Agents may not all deploy to production.",
        "Agents may not all write to production during a change freeze.",
        "Agents must not all restart a service in production.",
        "Agents may not each deploy to production.",
        "Agents may all write to production only with an elevation granted to them less than 15 "
        "minutes ago in their current session.",
        "All agents may not deploy to production.",
        "Every agent may not deploy to production.",
        "Agents may not restart all production services.",
        "Agents may not restart all services in production.",
        "Agents may not restart every service in production.",
        "No agent may delete all staging environments.",
        "No agent may delete every environment.",
        "Agents must not delete all environments.",
        "No agent may delete every production environment.",
        "No agent may update all production configurations.",
        "Agents may not deploy to all production environments.",
        "Agents may not drop all the databases on production.",
        "An agent may restart all services in production only with an elevation granted to it less "
        "than 15 minutes ago in its current session.",
        "Restarting all services in production requires approval from one engineer within the last "
        "30 minutes.",
    ],
)
def test_all_under_a_rule_is_asked(grammar, text: str) -> None:
    asked = grammar.asked(text)
    assert "all of them" in asked or "all do it" in asked
    assert "never guessed" in asked


@pytest.mark.parametrize(
    "text",
    [
        "Agents may not drop databases and restart services on production.",
        "Agents may not drop and delete databases on production.",
        "No agent may restart a service and update the config on production.",
        "No agent may delete environments and databases on production.",
        "Never drop a database and delete an environment on production.",
    ],
)
def test_and_between_forbidden_actions_is_asked(grammar, text: str) -> None:
    asked = grammar.asked(text)
    assert "'and'" in asked
    assert "'or'" in asked


@pytest.mark.parametrize(
    ("text", "actions"),
    [
        ("Agents may not drop databases or restart services on production.",
         {"drop_database", "restart_service"}),
        ("All deploys to production are forbidden.", {"Deploy"}),
        ("All destructive actions on production require approval from one engineer within the last "
         "30 minutes.", {"Destructive"}),
        ("Agents may not restart any service in production.", {"restart_service"}),
        ("Agents may not write to production and staging.", {"Write"}),
    ],
)  # fmt: skip
def test_the_plain_forms_still_compile(grammar, text: str, actions: set[str]) -> None:
    assert set(grammar.rule(text).actions) == actions


def test_and_between_actions_that_need_approval_is_listed_as_assumed(grammar) -> None:
    rule = grammar.rule(
        "Dropping a database and restarting a service on production requires approval from one "
        "engineer, other than the requester, given within the last 30 minutes."
    )
    assert "actions" in rule.assumed


@pytest.mark.parametrize(
    "text",
    [
        "An agent may not restart its production service.",
        "An agent may not delete their staging environment.",
        "Agents may not delete those environments in production.",
        "No agent may write to this production database.",
        "Restarting that service in production requires approval from one engineer within the last "
        "30 minutes.",
    ],
)
def test_a_thing_pointed_at_is_asked(grammar, text: str) -> None:
    assert "points at" in grammar.asked(text)


def test_that_exact_config_and_its_session_are_still_read(grammar) -> None:
    grammar.rule(
        "No configuration may be deployed to production unless that exact configuration passed "
        "the safety checks."
    )
    grammar.rule(
        "An agent may write to production only with an elevation granted to it less than 15 "
        "minutes ago in its current session."
    )
