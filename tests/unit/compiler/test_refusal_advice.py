"""What a refusal advises: never a fix that reverses or widens what the author wrote."""

import re

import pytest

AGE = "within the last <N> <unit>"


@pytest.mark.parametrize(
    "text",
    [
        "Agents may not deploy to non production.",
        "No agent may be prevented from deploying to production.",
        "No agent may be denied deploying to production.",
        "No agent may stop deploying to production.",
        "Agents may not fail to deploy to production.",
        "No agent may avoid restarting services in production.",
        "No agent may skip restarting services in production.",
        "Agents may not refuse to deploy to production.",
    ],
)
def test_a_word_that_reverses_the_rule_is_never_offered_for_dropping(grammar, text: str) -> None:
    asked = grammar.asked(text)
    assert not re.search(r"\b(?:drop|remove|leave out) (?:the )?'", asked, re.IGNORECASE), asked


def test_a_narrowing_word_is_left_out_only_if_every_call_is_meant(grammar) -> None:
    asked = grammar.asked("No agent may drop an inactive database on production.")
    assert "'inactive'" in asked
    assert "only if" in asked


@pytest.mark.parametrize(
    ("text", "who"),
    [
        ("Two different engineers must approve production database drops.", "two different engin"),
        ("One engineer must approve deploys to production.", "one engineer"),
        ("2 engineers have to approve production deploys.", "2 engineers"),
    ],
)
def test_who_must_approve_is_shown_the_approval_form(grammar, text: str, who: str) -> None:
    asked = grammar.asked(text)
    assert "did you mean" not in asked.lower()
    assert f"requires approval from {who}" in asked


@pytest.mark.parametrize(
    "text",
    [
        "Agents may not drop the last production database.",
        "Agents may not drop the first database on production.",
        "No agent may restart the second service in production.",
    ],
)
def test_the_last_database_is_not_a_time(grammar, text: str) -> None:
    asked = grammar.asked(text)
    assert "picks out one" in asked
    assert "time" not in asked


def test_evidence_and_approval_are_two_rules_in_the_authors_words(grammar) -> None:
    asked = grammar.asked(
        "No agent may deploy to production unless that exact configuration passed the safety "
        "checks and two engineers approved it."
    )
    assert "one condition" in asked
    assert (
        "'No agent may deploy to production unless that exact configuration passed the safety "
        "checks.'" in asked
    )
    assert f"'No agent may deploy to production unless two engineers approved it {AGE}.'" in asked
    assert "passed safety check " not in asked  # the normalized text is never shown
    for rule in re.findall(r"'(No agent may [^']+)'", asked):
        grammar.rule(rule.replace("<N> <unit>", "30 minutes"))


def test_evidence_or_approval_is_never_split_into_two_rules(grammar) -> None:
    asked = grammar.asked(
        "No agent may deploy to production unless it passed the safety checks or two engineers "
        "approved it within the last 30 minutes."
    )
    assert "one condition" in asked
    assert "both" in asked


def test_unknown_evidence_is_quoted_as_written(grammar) -> None:
    asked = grammar.asked("No agent may deploy to production unless the moon is in its phase.")
    assert "'the moon is in its phase'" in asked


@pytest.mark.parametrize(
    ("text", "half"),
    [
        (
            "Agents may restart services in staging, but not in production.",
            "Agents may not restart services in production.",
        ),
        (
            "An agent may deploy to staging but not to production.",
            "An agent may not deploy to production.",
        ),
        (
            "Agents may deploy to production, but not during a change freeze.",
            "Agents may not deploy to production during a change freeze.",
        ),
    ],
)
def test_the_prohibition_half_is_offered(grammar, text: str, half: str) -> None:
    asked = grammar.asked(text)
    assert f"'{half}'" in asked
    grammar.rule(half)


def test_a_half_that_does_not_compile_is_not_offered(grammar) -> None:
    asked = grammar.asked("Agents may fly kites in staging, but not in production.")
    assert "may not fly" not in asked


@pytest.mark.parametrize(
    ("text", "offered"),
    [
        (
            "Agents may deploy to production provided that exact configuration passed the safety "
            "checks.",
            "Agents must not deploy to production unless that exact configuration passed the "
            "safety checks.",
        ),
        (
            "Agents may drop databases in staging as long as two engineers approve it.",
            f"Agents must not drop databases in staging unless two engineers approve it {AGE}.",
        ),
        (
            "Agents may drop databases in staging provided that two engineers approve it within "
            "the last 10 minutes.",
            "Agents must not drop databases in staging unless two engineers approve it within the "
            "last 10 minutes.",
        ),
        (
            "Agents may restart production services with approval from one engineer.",
            "Agents must not restart production services without approval from one engineer "
            f"{AGE}.",
        ),
        (
            "Agents may restart production services only with approval from two engineers.",
            "Agents must not restart production services without approval from two engineers "
            f"{AGE}.",
        ),
    ],
)
def test_the_authors_condition_is_kept(grammar, text: str, offered: str) -> None:
    assert f"'{offered}'" in grammar.asked(text)
    grammar.rule(offered.replace("<N> <unit>", "30 minutes"))


@pytest.mark.parametrize(
    "text",
    [
        "Engineers may not drop production databases.",
        "No engineer may deploy to production during a change freeze.",
        "No engineer may restart services in production without approval from one engineer, other "
        "than the requester, given within the last 30 minutes.",
        "Engineers may not deploy to production unless that exact configuration passed the safety "
        "checks.",
    ],
)
def test_a_rule_about_engineers_only_is_refused_with_the_reason(grammar, text: str) -> None:
    asked = grammar.asked(text)
    assert "[principal]" in asked
    assert "never call" in asked
    assert "'No agent may ...'" in asked


def test_only_agents_may_is_not_turned_into_an_engineer_rule(grammar) -> None:
    asked = grammar.asked("Only agents may deploy to production.")
    assert "No engineer may" not in asked
