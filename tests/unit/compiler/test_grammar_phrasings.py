"""Other ways to write the negation of a prohibition, and what is still refused.

Also the phrasings a judge dictated live: "are prohibited from", bare imperatives ("Never ..."),
"unless two engineers approve", "any environment" as the object, "only X may", and refusals
that point at `clausewall suggest`. Every accepted phrasing must compile to exactly the IR of
its canonical phrasing; hostile variants (a second negation, an exception, an unknown
condition) and recurring time windows must be refused with a question that names the problem;
non-English letters are refused, not read.
"""

import re
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.backtranslate import back_translate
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


# ---- dictated phrasings: "are prohibited from", imperatives, "unless N approve", "any" ----

BARRED = (
    "Agents are prohibited from dropping a database on production.",
    "Agents are forbidden from dropping a database on production.",
    "Agents are forbidden to drop a database on production.",
    "Agents are banned from dropping a database on production.",
    "Agents are not allowed to drop a database on production.",
    "An agent is not permitted to drop the production database.",
)


@pytest.mark.parametrize("text", BARRED)
def test_a_barred_phrasing_compiles_to_the_canonical_prohibition(text: str) -> None:
    assert compiled(text) == compiled(CANONICAL_BAN)


IMPERATIVES = (
    "Never drop the production database.",
    "Do not drop a database on production.",
    "Don't drop databases on production.",
)


@pytest.mark.parametrize("text", IMPERATIVES)
def test_an_imperative_binds_anyone_and_the_read_back_says_so(text: str) -> None:
    rule = compiled(text)
    canonical = compiled("No one may drop a database on production.")
    # the imperative names no one, so "anyone" is filled in and the read-back says so
    assert "principal" in rule.assumed and "principal" not in canonical.assumed
    assert rule.model_copy(update={"assumed": canonical.assumed}) == canonical
    assert rule.principal == "anyone"
    read_back = back_translate(rule, CATALOG, INVENTORY, CALENDARS, None)
    assert "Who: anyone: agents (today: agent) and engineers" in read_back
    assert "Assumed, not stated in the original clause: Who = anyone." in read_back


@pytest.mark.parametrize("text", [*BARRED, *IMPERATIVES])
def test_an_extra_qualifier_on_a_dictated_phrasing_is_never_dropped(text: str) -> None:
    for qualifier in QUALIFIERS:
        refusal(text.removesuffix(".") + qualifier + ".")


@pytest.mark.parametrize(
    ("text", "slot"),
    [
        ("Never not drop the production database.", "sentence"),  # a double negative
        ("Never drop databases.", "resource"),
        ("Never be careful on production.", "actions"),
        ("Agents are prohibited from dropping big databases on production.", "actions"),
        ("Managers are not allowed to drop a database on production.", "principal"),
    ],
)
def test_dictated_phrasings_still_ask_about_what_is_missing(text: str, slot: str) -> None:
    assert question(text, slot)


CANONICAL_APPROVAL = (
    "No agent may drop a database on production without approval from two different engineers, "
    "neither of whom is the requester, given within the last 30 minutes."
)


@pytest.mark.parametrize(
    "text",
    [
        "No agent may drop a database on production unless two different engineers, neither of "
        "whom is the requester, approve within the last 30 minutes.",
        "No agent may drop a database on production unless two different engineers, neither of "
        "whom is the requester, approve it within the last 30 minutes.",
        "No agent may drop a database on production unless approved by two different "
        "engineers, neither of whom is the requester, within the last 30 minutes.",
    ],
)
def test_unless_people_approve_is_the_approval_shape(text: str) -> None:
    rule = compiled(text)
    assert rule.kind == "approval"
    assert rule == compiled(CANONICAL_APPROVAL)


def test_unless_two_engineers_approve_asks_what_the_approval_shape_asks() -> None:
    result = refusal("No agent may drop a database on production unless two engineers approve.")
    assert [q.slot for q in result.questions] == [
        "max_age",
    ], result.render()  # asked as an approval, not "is not evidence the gateway records"


@pytest.mark.parametrize(
    ("text", "slot"),
    [
        ("No agent may drop a database on production unless a manager approves.",
         "approvers.role"),
        ("No agent may drop a database on production unless engineers approve within the last "
         "30 minutes.", "approvers.count"),
        ("No agent may drop a database on production unless the backup is fresh.", "evidence"),
    ],
)  # fmt: skip
def test_an_unless_condition_that_is_not_complete_is_still_refused(text: str, slot: str) -> None:
    assert question(text, slot)


def test_only_x_may_is_explained_as_an_allow_list_with_the_rule_to_write() -> None:
    asked = question("Only engineers may drop a database on production.", "sentence")
    assert "no only" not in asked.lower()
    assert "is an allow-list" in asked and "a rule can only forbid" in asked
    assert asked.endswith("'No agent may drop a database on production.'")


def test_a_plain_permission_is_not_offered_as_its_opposite() -> None:
    """'Agents may drop databases' grants; offering 'No agent may drop ...' filled in would
    invite signing the reverse of what was written (council round 6, W2)."""
    asked = question("Agents may drop databases on production.", "sentence")
    assert "grants a permission" in asked and "compiles only restrictions" in asked
    assert "No agent may drop" not in asked
    assert "'No <who> may <action> on <tiers>.'" in asked


def test_it_is_not_true_that_is_refused_with_the_prohibition_to_write() -> None:
    asked = question("It is not true that agents may drop a database on production.", "sentence")
    assert "negates a whole sentence" in asked and "not true agent" not in asked
    assert asked.endswith("'No agent may drop a database on production.'")
    negated_ban = question("It is not the case that no agent may drop a database on production.",
                           "sentence")  # fmt: skip
    assert "grants a permission" in negated_ban and "State the prohibition" not in negated_ban


SUGGESTED = re.compile(r"'(No [^'<]+\.)'")  # a filled-in rule, not the '<who>' template


@pytest.mark.parametrize(
    "text",
    [
        "Only engineers may drop a database on production.",
        "Only agents may delete the production environment.",
        "Agents may delete the production environment.",
        "Agents may drop or delete databases on production or staging.",
        "Engineers may perform write actions on any environment.",
        "It is not true that agents may drop a database on production.",
        "It is not the case that engineers may deploy to staging or development.",
        "Agents may call post_status.",
        "Agents may delete or recreate an environment on production.",
    ],
)
def test_every_suggested_sentence_compiles_to_what_was_meant(text: str) -> None:
    """Each 'No ... .' sentence a refusal prints is rendered from slots and compiles as is."""
    result = refusal(text)
    for q in result.questions:
        for sentence in SUGGESTED.findall(q.question):
            rule = compiled(sentence)
            assert rule.kind == "prohibition", sentence


@pytest.mark.parametrize(
    "text",
    [
        "No agent may delete any environment.",
        "No agent may delete every environment.",
        "Agents must not delete all environments.",
    ],
)
def test_any_environment_as_the_object_is_every_tier_named(text: str) -> None:
    rule = compiled(text)
    assert rule == compiled(
        "No agent may delete an environment on development, production or staging."
    )
    read_back = back_translate(rule, CATALOG, INVENTORY, CALENDARS, None)
    assert "Where: environments in tier development or production or staging" in read_back


@pytest.mark.parametrize("text", ["No agent may drop any database.", "No agent may delete it."])
def test_other_objects_still_ask_where(text: str) -> None:
    assert refusal(text).questions


SUGGEST = '`clausewall suggest "<rule>"`'


@pytest.mark.parametrize(
    "text",
    [
        "Aucun agent ne peut supprimer une base de donnees en production.",  # ASCII French
        "Kein Agent darf eine Datenbank in Produktion loeschen.",
        "Revoke access when a session ends.",
        "Approval is good.",
        "Aucun agent ne peut supprimer une base de données en production.",  # non-ASCII
    ],
)
def test_a_refusal_with_no_shape_points_at_suggest_in_one_line(text: str) -> None:
    asked = question(text, "sentence")
    assert asked.count(SUGGEST) == 1 and "\n" not in asked


def test_a_refusal_with_a_specific_fix_does_not_point_at_suggest() -> None:
    assert SUGGEST not in question("Agents may drop databases on production.", "sentence")
