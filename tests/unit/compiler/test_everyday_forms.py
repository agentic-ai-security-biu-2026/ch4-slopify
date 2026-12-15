"""Everyday wordings compile to exactly the rule of their plain form; near misses are refused."""

from pathlib import Path

import pytest

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.clauses import Clause
from clausewall.compiler.patterns import load_lexicon, parse_clause
from clausewall.ir import AnyRule, load_calendar
from clausewall.signoff_text.backtranslate import back_translate

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
SLOPIFY = load_lexicon(vocabulary=POLICIES / "vocabulary.yaml")

BAN = "No agent may drop a database on production."
NO_ONE = "No one may drop a database on production."
WINDOW = "During a change freeze, no agent may deploy to production."
HALF_HOUR = "within the last 30 minutes."
TWO = f"Dropping a production database requires approval from two engineers {HALF_HOUR}"
CHECKED = "No configuration may be deployed to production unless it passed the safety checks."


def parse(text: str) -> AnyRule | Refusal:
    clause = Clause("E1", text, "e.md", 1, "0" * 64)
    return parse_clause(clause, CATALOG, INVENTORY, CALENDARS, lexicon=SLOPIFY)


def compiled(text: str) -> AnyRule:
    rule = parse(text)
    assert not isinstance(rule, Refusal), rule.render()
    return rule


def questions(text: str) -> str:
    result = parse(text)
    assert isinstance(result, Refusal), f"compiled: {result}"
    return " ".join(q.question for q in result.questions)


@pytest.mark.parametrize(
    ("text", "plain"),
    [
        ("Agents cannot drop a database on production.", BAN),
        ("Agents must never drop a production database.", BAN),
        ("No agent can drop a database from production.", BAN),
        ("Agents are barred from dropping production databases.", BAN),
        ("For production, agents may not drop a database.", BAN),
        ("On production, agents may not drop a database.", BAN),
        ("Production databases cannot be dropped by agents.", BAN),
        ("Nobody can drop a database on production.", NO_ONE),
        ("Production databases must not be dropped.", NO_ONE),
        ("Throughout the change freeze, no agent may deploy to production.", WINDOW),
        ("No agent may deploy to production for the duration of the change freeze.", WINDOW),
        ("Whenever a change freeze is active, no agent may deploy to production.", WINDOW),
        ("No agent may deploy to production as long as a change freeze is active.", WINDOW),
        (TWO.replace("two engineers", "any two engineers"), TWO),
        (TWO.replace("two engineers", "a minimum of two engineers"), TWO),
        (TWO.replace("approval from", "approval by"), TWO),
        (TWO.replace("approval from", "the approval of"), TWO),
        ("A configuration must pass the safety checks before it is deployed to production.",
         CHECKED),
    ],
)  # fmt: skip
def test_an_everyday_form_is_the_plain_rule(text: str, plain: str) -> None:
    unsaid = {"assumed", "source"}
    assert compiled(text).model_dump(exclude=unsaid) == compiled(plain).model_dump(exclude=unsaid)


def test_a_passive_that_names_no_one_says_so_in_the_read_back() -> None:
    rule = compiled("Production databases must not be dropped.")
    assert "principal" in rule.assumed
    text = back_translate(rule, CATALOG, INVENTORY, CALENDARS)
    assert "Assumed, not stated in the original clause: Who = anyone." in text


@pytest.mark.parametrize(
    "text",
    [
        "Agents are not barred from deploying to production.",
        "Production databases must not be dropped only during a change freeze.",
        "Only during a change freeze must production databases not be dropped.",
        "Production databases may be dropped by agents without approval.",
        "Production services must be restarted by agents.",
        "It is not true that production databases must not be dropped.",
        "Not all production databases can be dropped by agents.",
        "Production databases must not be dropped by agents unless it is a change freeze.",
        "No agent may deploy to production except in a change freeze.",
        "Agents must not deploy to production within 30 minutes of a change freeze.",
        "Agents must not deploy to production in a change freeze or on staging.",
        "No agent may drop either a database on production or an environment on staging.",
        "For staging, agents may not drop a production database.",
        "Production databases must not be dropped during the freeze without approval from two "
        "engineers within the last 30 minutes.",
        "Agents must not need approval from two engineers within the last 30 minutes before "
        "dropping a production database.",
        "Agents must get three approvals from two engineers within the last 30 minutes before "
        "dropping a production database.",
        "Dropping a production database requires approval from either one or two engineers within "
        "the last 30 minutes.",
        "No one can be deployed to production.",
    ],
)
def test_a_near_miss_is_refused(text: str) -> None:
    questions(text)


@pytest.mark.parametrize(
    ("text", "said", "not_said"),
    [
        ("All writes to production are forbidden outside change freezes.", "even the opposite",
         "During <calendar>"),
        ("Dropping a production database needs one approval within the last 30 minutes.",
         "how many approvals are needed, but not whose", "names no role"),
        ("No agent and engineer may drop a production database.", "'No agent or engineer may",
         "grants a permission"),
        (TWO.replace("two", "two two"), "'two two' repeats a word", "which role"),
    ],
)  # fmt: skip
def test_a_refusal_names_the_real_problem(text: str, said: str, not_said: str) -> None:
    asked = questions(text)
    assert said in asked and not_said not in asked


def test_an_agent_is_never_offered_as_approver() -> None:
    result = parse(TWO.replace("engineers", "agents"))
    assert isinstance(result, Refusal)
    (asked,) = [q for q in result.questions if q.slot == "approvers.role"]
    assert asked.hint == ("engineer",)
