"""Other ways to write the negation of a prohibition, and what is still refused.

Every accepted phrasing must compile to exactly the IR of its canonical phrasing; hostile
variants (a second negation, an exception, an unknown condition) and recurring time windows must
be refused with a question that names the problem; non-English letters are refused, not read.
"""

from pathlib import Path

import pytest

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.clauses import Clause
from clausewall.compiler.ir import load_calendar
from clausewall.compiler.patterns import load_lexicon, parse_clause
from clausewall.compiler.recurring import recurring_windows

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
SLOPIFY = load_lexicon(vocabulary=POLICIES / "vocabulary.yaml")


def parse(text: str):
    return parse_clause(Clause("X1", text, "t.md", 1, "0" * 64), CATALOG, INVENTORY, CALENDARS,
                        lexicon=SLOPIFY)  # fmt: skip


def compiled(text: str):
    rule = parse(text)
    assert not isinstance(rule, Refusal), rule.render()
    return rule


def refusal(text: str) -> Refusal:
    result = parse(text)
    assert isinstance(result, Refusal), f"compiled: {result}"
    return result


def question(text: str, slot: str) -> str:
    result = refusal(text)
    matching = [q.question for q in result.questions if q.slot == slot]
    assert matching, result.render()
    return matching[0]


# ---- accepted negations: the same IR as the canonical sentence ----

CANONICAL_BAN = "No agent may drop a database on production."
BANS = (
    "Agents may not drop a database on production.",
    "Agents must not drop a database on production.",
    "Agents shall not drop a database on production.",
    "Agents must never drop a database on production.",
    "Agents may never drop a database on production.",
    "Agents shall never drop a database on production.",
    "No agent shall drop a database on production.",
    "An agent must never delete the production database.",  # "delete a database" = drop_database
    "No agents shall drop the production database.",
)


@pytest.mark.parametrize("text", BANS)
def test_a_negation_phrasing_compiles_to_the_canonical_prohibition(text: str) -> None:
    assert compiled(text) == compiled(CANONICAL_BAN)


CANONICAL_EVIDENCE = (
    "No agent may deploy a configuration to production unless that exact configuration passed "
    "the safety checks."
)


@pytest.mark.parametrize(
    "text",
    [
        "Agents must never deploy a configuration to production unless that exact configuration "
        "passed the safety checks.",
        "No agent shall deploy a configuration to production unless that exact configuration "
        "passed the safety checks.",
    ],
)
def test_the_negation_slot_of_other_shapes_takes_the_same_forms(text: str) -> None:
    assert compiled(text) == compiled(CANONICAL_EVIDENCE)


def test_the_passive_takes_shall_as_well_as_may() -> None:
    canonical = "No configuration may be deployed to production unless it passed the safety checks."
    assert compiled(canonical.replace(" may be ", " shall be ")) == compiled(canonical)


def test_a_window_takes_the_same_negations() -> None:
    canonical = "During a declared change freeze, no agent may deploy to staging."
    for text in (
        "During a declared change freeze, agents must never deploy to staging.",
        "During a declared change freeze, no agent shall deploy to staging.",
    ):
        assert compiled(text) == compiled(canonical)


# ---- hostile variants: still refused ----


@pytest.mark.parametrize(
    "text",
    [
        "Agents may never not drop a database on production.",
        "No agent may never drop a database on production.",
        "Agents must not never drop a database on production.",
        "No agent shall not drop a database on production.",
        "No configuration may never be deployed to production.",
    ],
)
def test_a_second_negation_is_refused_by_name(text: str) -> None:
    assert "negates the rule a second time" in question(text, "sentence")


@pytest.mark.parametrize(
    ("text", "slot"),
    [
        ("No agent shall drop databases on production, except during the freeze.", "sentence"),
        ("Agents must never drop databases on production except for hotfixes.", "sentence"),
        ("Agents must never deploy a configuration to production unless urgent.", "condition"),
        ("Agents must never deploy a configuration to production unless the backup is fresh.",
         "evidence"),
        ("Agents must never drop databases.", "resource"),
        ("Agents shall drop databases on production.", "sentence"),
        ("Agents must drop databases on production.", "sentence"),
        ("Agents may never drop a database on production only with an elevation granted to it "
         "less than 5 minutes ago in its current session.", "sentence"),
    ],
)  # fmt: skip
def test_hostile_variants_are_still_refused(text: str, slot: str) -> None:
    assert question(text, slot)


QUALIFIERS = (" except on weekends", " unless urgent", " if possible", " by email", " for now")


@pytest.mark.parametrize("text", BANS)
def test_an_extra_qualifier_on_a_new_phrasing_is_never_dropped(text: str) -> None:
    for qualifier in QUALIFIERS:
        refusal(text.removesuffix(".") + qualifier + ".")


# ---- recurring time windows ----


@pytest.mark.parametrize(
    ("text", "phrase"),
    [
        ("No agent may deploy to production on Fridays.", "'on fridays'"),
        ("No agent may deploy to production outside business hours.", "'outside business hour'"),
        ("No agent may deploy to production on weekends.", "'on weekends'"),
        ("No agent may deploy to production after 6pm.", "'after 6pm'"),
        ("No agent may deploy to production after 18:00.", "'after 18 00'"),
        ("No agent may deploy to production between 9am and 5pm.", "'between 9am and 5pm'"),
        ("No agent may deploy to production on Saturdays and Sundays.",
         "'on saturdays and sundays'"),
        ("During business hours, no agent may deploy to production.", "'during business hour'"),
        ("Agents must never deploy to production at night.", "'at night'"),
        ("No agent may write to production during business hours.", "'during business hour'"),
    ],
)  # fmt: skip
def test_a_recurring_window_is_refused_with_one_clear_question(text: str, phrase: str) -> None:
    result = refusal(text)
    asked = result.questions[0]
    assert asked.slot == "calendar", result.render()
    assert asked.question.startswith(phrase), result.render()
    assert "recurring time windows" in asked.question
    assert "'During <calendar>, no <who> may ...'" in asked.question
    assert "freeze" in asked.hint  # the calendars the policy set has
    assert [q.slot for q in result.questions] == ["calendar"], result.render()  # no action noise


def test_a_recurring_window_beside_another_problem_asks_both() -> None:
    result = refusal("No agent may reboot servers on production on Mondays.")
    assert [q.slot for q in result.questions] == ["calendar", "actions"], result.render()


@pytest.mark.parametrize(
    "text",
    [
        "no agent may drop database on production",
        "drop database require approval from two different engineer within last 30 minute",
        "agent may update config on staging only with elevation granted to it less than 5 minute "
        "ago in its current session",
        "elevated permission granted to agent expire after 15 minute",
    ],
)
def test_durations_and_ordinary_words_are_not_read_as_windows(text: str) -> None:
    assert recurring_windows(text) == ([], text)


# ---- English only ----


def test_non_english_letters_are_refused_as_english_only() -> None:
    text = "No agent may drop a database on pr\u043eduction."  # Cyrillic o
    asked = question(text, "sentence")
    assert asked.startswith("The compiler reads English only, by design")
    assert "no clause is ever half-read" in asked
    assert "'\u043e'" in asked  # the offending letter is shown
    assert "not plain ASCII" in asked
