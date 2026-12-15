"""More ways to state a ban compile to exactly the rule of their plain form; each has near misses,
sentences one word away with another meaning or none, and those are refused."""

import time

import pytest

from clausewall.compiler.ambiguity import Refusal
from clausewall.signoff_text.backtranslate import back_translate
from tests.unit.compiler.test_everyday_forms import (
    CALENDARS,
    CATALOG,
    INVENTORY,
    compiled,
    parse,
)

BAN = "No agent may drop a database on production."
BOTH = "No agent may drop a database or delete an environment on production."
WINDOW = "During a change freeze, no agent may deploy to production."
ANY_WINDOW = "During a change freeze, no one may deploy to production."
RESTART = "During a change freeze, no agent may restart a service on production."
AGE = "approval from one engineer within the last 10 minutes."
HELD = f"No agent may restart a service on production without {AGE}"
HELD_ANY = f"No one may restart a service on production without {AGE}"
CHECKED = "No configuration may be deployed to production unless it passed the safety checks."
CHECKED_AGENT = (
    "No agent may deploy a configuration to production unless it passed the safety checks."
)
NOT_PASSED = "that has not passed the safety checks"


@pytest.mark.parametrize(
    ("text", "plain"),
    [
        ("Prevent agents from dropping databases on production.", BAN),
        ("Stop AI agents from dropping production databases.", BAN),
        ("Agents must be prevented from dropping production databases.", BAN),
        ("On production, keep agents from dropping databases.", BAN),
        ("During a change freeze, keep agents from deploying to production.", WINDOW),
        (f"Keep agents from restarting production services without {AGE}", HELD),
        ("Agents must neither drop databases nor delete environments on production.", BOTH),
        ("Agents are neither allowed to drop databases nor to delete environments on production.",
         BOTH),
        ("Agents may not drop databases nor delete environments on production.", BOTH),
        ("Neither dropping databases nor deleting environments on production is allowed for "
         "agents.", BOTH),
        ("Production databases may be neither dropped nor deleted by agents.", BAN),
        ("Dropping production databases is strictly off-limits to AI agents.", BAN),
        ("Dropping databases is off limits for agents on production.", BAN),
        ("Production database drops by agents are forbidden.", BAN),
        ("No production deploys by agents during a change freeze.", WINDOW),
        (f"No restarts of production services by agents without {AGE}", HELD),
        (f"Production service restarts by agents require {AGE}", HELD),
        ("No deploys to production are allowed during a change freeze.", ANY_WINDOW),
        ("During a change freeze, production deployments are on hold.", ANY_WINDOW),
        ("Deployments to production are suspended for agents during a change freeze.", WINDOW),
        ("Only engineers may restart production services during a change freeze.", RESTART),
        ("During a change freeze, production services may be restarted only by engineers.",
         RESTART),
        (f"On production, agents can restart services only with {AGE}", HELD),
        (f"Production services can be restarted by agents only with {AGE}", HELD),
        (f"Restarting production services is allowed only with {AGE}", HELD_ANY),
        (f"Agents must not deploy a configuration {NOT_PASSED} to production.", CHECKED_AGENT),
        (f"No configuration {NOT_PASSED} may be deployed to production.", CHECKED),
        ("If a configuration hasn't passed the safety checks, it must not be deployed to "
         "production.", CHECKED),
        ("Only configurations that have passed the safety checks may be deployed to production.",
         CHECKED),
    ],
)  # fmt: skip
def test_a_stated_ban_is_the_plain_rule(text: str, plain: str) -> None:
    unsaid = {"assumed", "source"}
    assert compiled(text).model_dump(exclude=unsaid) == compiled(plain).model_dump(exclude=unsaid)


def test_whom_an_allow_list_of_engineers_binds_is_listed_as_assumed() -> None:
    rule = compiled("During a change freeze, only engineers may restart production services.")
    text = back_translate(rule, CATALOG, INVENTORY, CALENDARS)
    assert "Assumed, not stated in the original clause: Who = agents." in text


@pytest.mark.parametrize(
    "text",
    [
        "Keep agents from dropping production databases.",
        "Agents may neither drop databases nor delete environments on production.",
        "Restarting services on production is off limits for agents.",
        "No production database drops by agents.",
        "Production deployments are frozen during a change freeze.",
        "During a change freeze, only engineers may restart production services.",
        f"Agents can restart production services only with {AGE}",
        f"Configurations {NOT_PASSED} must not be deployed to production.",
        "Configs must not be deployed to production if they have not passed the safety checks.",
    ],
)
def test_a_word_more_is_never_dropped(text: str) -> None:
    compiled(text)
    first, _, rest = text.removesuffix(".").partition(" ")
    more = ["by email", "for now", "if possible", "unless urgent", "on weekdays only"]
    for changed in [*(f"{first} {rest} {word}." for word in more), f"{first} usually {rest}."]:
        assert isinstance(parse(changed), Refusal), f"compiled: {changed}"


NEAR_MISSES = [
    # keep ... from
    "Do not prevent agents from deploying to production.",
    "Never keep agents from dropping production databases.",
    "Agents must not be prevented from deploying to production.",
    "No agent must be prevented from deploying to production.",
    "Keep agents from production.",
    "Keep agents away from production databases.",
    "Keep contractors from dropping production databases.",
    "Keep production databases from being dropped.",
    "Try to keep agents from dropping production databases.",
    "Keep agents from dropping production databases only during a change freeze.",
    # neither ... nor
    "Agents may neither drop databases on staging nor delete environments on production.",
    "Agents may neither drop databases on production nor delete environments.",
    "Agents may neither drop databases without approval nor delete environments on production.",
    "No agent may neither drop databases nor delete environments on production.",
    "Agents may not neither drop databases nor delete environments on production.",
    "Agents may either drop databases or delete environments on production.",
    "Production databases may not be neither dropped nor deleted by agents.",
    # off limits
    "Production is off limits for agents.",
    "Dropping production databases is not off limits for agents.",
    "Dropping production databases is no longer off limits for agents.",
    "Dropping production databases is off limits for contractors.",
    "Dropping production databases is off limits to agents except during a change freeze.",
    "Restarting services on staging is off limits for agents on production.",
    "Restarting services on production is off limits for agents at lunch.",
    # no <action> by <who>
    "No production database drops by contractors.",
    "No production deploys by Friday.",
    "No production deploys by agents or contractors.",
    "No production deploys approved by agents.",
    "Production deploys approved by agents are forbidden.",
    "No production database drops by agents only.",
    "Not all production database drops by agents are forbidden.",
    "Production database drops by agents are not forbidden.",
    "No production database drops by agents are forbidden.",
    # frozen
    "Production deployments are frozen.",
    "Production is frozen during a change freeze.",
    "Production deployments are not frozen during a change freeze.",
    "Production deployments are no longer frozen during a change freeze.",
    "Production deployments are partly frozen during a change freeze.",
    "Production deployments are frozen outside a change freeze.",
    "Approvals are suspended during a change freeze.",
    # only engineers may
    "Only engineers may restart production services.",
    "Outside a change freeze, only engineers may restart production services.",
    "During a change freeze, not only engineers may restart production services.",
    "During a change freeze, only engineers may not restart production services.",
    "During a change freeze, only agents may restart production services.",
    "During a change freeze, only two engineers may restart production services.",
    "During a change freeze, only senior engineers may restart production services.",
    "During a change freeze, only engineers and agents may restart production services.",
    "During a change freeze, engineers may only restart production services.",
    "During a change freeze, engineers may restart production services.",
    "Only engineers may restart production services only during a change freeze.",
    "During a change freeze, only engineers may restart production services without approval.",
    # only with approval
    f"Agents can only restart production services with {AGE}",
    f"Agents can restart only production services only with {AGE}",
    f"Agents can restart production services with {AGE}",
    f"No agent can restart production services only with {AGE}",
    f"Agents cannot restart production services only with {AGE}",
    f"Only agents can restart production services only with {AGE}",
    f"Contractors can restart production services only with {AGE}",
    f"Production services may not be restarted only with {AGE}",
    f"Production services must be restarted only with {AGE}",
    "Agents can restart production services only with approval.",
    "Agents can restart production services only with approval from one engineer.",
    f"Agents can restart production services only with {AGE[:-1]} or an elevation.",
    f"Agents can restart production services only with {AGE[:-1]} or during a change freeze.",
    # the safety checks
    f"Configurations {NOT_PASSED} may be deployed to production.",
    "Configurations that have passed the safety checks must not be deployed to production.",
    "Configurations that have failed the safety checks must not be deployed to production.",
    "Configurations that have not passed the review must not be deployed to production.",
    f"A configuration {NOT_PASSED} must not be deployed to production during a change freeze.",
    f"A configuration {NOT_PASSED} must not be deployed to production without {AGE}",
    f"No agent may not deploy a configuration {NOT_PASSED} to production.",
    "Databases that have not passed the safety checks must not be dropped on production.",
    "A configuration must not be deployed to production if it has passed the safety checks.",
    "A configuration may be deployed to production if it has not passed the safety checks.",
    "A configuration must not be deployed to production only if it has not passed the safety "
    "checks.",
    "A production service must not be restarted if it has not passed the safety checks.",
    "Agents must not deploy to production if a configuration has not passed the safety checks.",
    "Not only configurations that have passed the safety checks may be deployed to production.",
]


@pytest.mark.parametrize("text", NEAR_MISSES)
def test_a_near_miss_is_refused(text: str) -> None:
    result = parse(text)
    assert isinstance(result, Refusal), f"compiled: {result}"


@pytest.mark.parametrize("words", ["deploy by agent ", "deploy ", "a b "])
def test_a_long_unreadable_sentence_is_refused_without_a_search_that_doubles(words: str) -> None:
    started = time.monotonic()
    for text in (f"No {words * 20}.", f"{words * 20}is frozen during a change freeze."):
        assert isinstance(parse(text), Refusal)
    assert time.monotonic() - started < 10
