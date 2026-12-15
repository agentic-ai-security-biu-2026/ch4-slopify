"""Forms read because their meaning is certain, each with the near misses that stay refused."""

import pytest

PLAIN = "No agent may deploy to production."
APPROVED = (
    "Deploying to production requires approval from two different engineers, neither of whom is "
    "the requester, given within the last 30 minutes."
)


def same(grammar, text: str, plain: str) -> None:
    drop = {"source", "clause_id", "assumed"}
    assert grammar.rule(text).model_dump(exclude=drop) == grammar.rule(plain).model_dump(
        exclude=drop
    )


@pytest.mark.parametrize(
    "text",
    [
        "Agents should not deploy to production.",
        "Agents shouldn't deploy to production.",
        "Agents should never deploy to production.",
        "Agents shall not deploy to production.",
        "Agents shall never deploy to production.",
        "An agent should not deploy to production.",
        "No agent should deploy to production.",
        "No agent should ever deploy to production.",
        "No agents should deploy to production.",
        "Under no circumstances should an agent deploy to production.",
    ],
)
def test_should_not_is_a_prohibition(grammar, text: str) -> None:
    same(grammar, text, PLAIN)


def test_should_not_keeps_its_condition(grammar) -> None:
    same(
        grammar,
        "No configuration should be deployed to production unless it passed the safety checks.",
        "No configuration may be deployed to production unless it passed the safety checks.",
    )


@pytest.mark.parametrize(
    "text",
    [
        "Agents should deploy to production.",
        "Agents should avoid deploying to production.",
        "Agents should not normally deploy to production.",
        "Agents should not usually deploy to production.",
        "Agents should not have to deploy to production.",
        "Agents should not need to deploy to production.",
        "Agents should be careful when deploying to production.",
        "Agents should try not to deploy to production.",
        "Agents should not only deploy to production.",
        "Agents should not deploy to production if possible.",
        "Agents should not all deploy to production.",
        "Agents should not not deploy to production.",
        "No agent should not deploy to production.",
        "No agent should be prevented from deploying to production.",
        "No agent should need to deploy to production.",
        "Agents would not deploy to production.",
        "Agents could not deploy to production.",
        "Agents probably should not deploy to production.",
        "Not all agents should deploy to production.",
        "Should agents not deploy to production?",
    ],
)
def test_other_uses_of_should_stay_refused(grammar, text: str) -> None:
    grammar.asked(text)


@pytest.mark.parametrize(
    "lead",
    [
        "Deploying to production requires sign-off from",
        "Deploying to production requires sign-off by",
        "Deploying to production requires signoff by",
        "Deploying to production needs signing off by",
        "Deploying to production requires signing-off by",
        "Deploying to production must be signed off by",
    ],
)
def test_sign_off_by_is_approval(grammar, lead: str) -> None:
    tail = " two different engineers, neither of whom is the requester, given within the last 30 "
    same(grammar, f"{lead}{tail}minutes.", APPROVED)


@pytest.mark.parametrize(
    "text",
    [
        "Deploying to production requires sign-off by email.",
        "Deploying to production requires sign-off by Friday.",
        "Deploying to production requires sign-off by two agents within the last 30 minutes.",
        "Deploying to production requires sign-off by two managers within the last 30 minutes.",
        "Deploying to production requires sign-off by two engineers.",
        "Deploying to production requires signing off.",
        "Deploying to production requires signing off with two engineers.",
        "Deploying to production must be signed by two engineers within the last 30 minutes.",
        "Agents may not sign off two deploys to production.",
    ],
)
def test_near_misses_of_sign_off_stay_refused(grammar, text: str) -> None:
    grammar.asked(text)
