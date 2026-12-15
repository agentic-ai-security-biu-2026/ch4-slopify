"""Edge cases of the rule grammar a skeptic reviewer probed: each is refused with the reason that
is actually true, or compiles exactly as written. Nothing here is guessed.

- "may only <action> ... with an elevation" is refused (``only`` may limit the places too),
  and so is "may only <action> ... if|when|after|once <condition>", however it is said;
- a policy set declares word forms in its vocabulary, plurals of its objects need no entry, and
  the core lexicon holds no word of the guide example's domain;
- a calendar window whose id repeats its calendar's name ("close-2026-12" of "close") is read as
  the calendar, not as one window;
- refusal reasons: argument qualifiers, a value limit, a note after the rule, "When the freeze
  ends", a word outside the vocabulary (no spelling guess), "twelve", "and the week after";
- setup messages name the vocabulary file, and "not inside" says what to do;
- the passive obligation "The deletion of a database must be approved ..." is the approval rule;
- ``clausewall suggest`` warns when an action is widened to a group.
"""

import shutil
from pathlib import Path

import pytest
import yaml

from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import BuildError, Inputs, load_inputs, parse
from clausewall.compiler.clauses import Clause
from clausewall.compiler.lexicon import LEXICON_PATH, parse_lexicon
from clausewall.suggest.crosscheck import warnings

ROOT = Path(__file__).resolve().parents[2]
SLOPIFY = load_inputs(ROOT, Path("policies/slopify-runbook.md"), Path("policies"))
GUIDE = ROOT / "examples" / "guide-policies"
TIERS = ("production", "staging", "development")


def read(inputs: Inputs, text: str):
    return parse(inputs, Clause("Q1", text, "q.md", 1, "0" * 64))


def questions(inputs: Inputs, text: str) -> list[tuple[str, str]]:
    result = read(inputs, text)
    assert isinstance(result, Refusal), f"compiled: {text}"
    return [(q.slot, q.question) for q in result.questions]


def guide_copy(tmp_path: Path, vocabulary: dict | None = None, **files: str) -> Inputs:
    """The guide example's policy set in ``tmp_path``, with its vocabulary replaced or extended."""
    policies = tmp_path / "policies"
    shutil.copytree(GUIDE, policies, ignore=shutil.ignore_patterns("bundle*"))
    if vocabulary is not None:
        (policies / "vocabulary.yaml").write_text(yaml.safe_dump(vocabulary), encoding="utf-8")
    for name, text in files.items():
        (policies / name).write_text(text, encoding="utf-8")
    return load_inputs(tmp_path, policies / "runbook.md", policies)


def guide_vocabulary() -> dict:
    return yaml.safe_load((GUIDE / "vocabulary.yaml").read_text(encoding="utf-8"))


# ---- 1. "may only <action> with an elevation" ----


@pytest.mark.parametrize("tier", ["production", "staging"])
def test_may_only_with_an_elevation_is_refused_with_the_rule_that_compiles(tier: str) -> None:
    said = (
        f"An agent may only deploy to {tier} with an elevation granted to it less than 15 "
        "minutes ago in its current session."
    )
    ((slot, question),) = questions(SLOPIFY, said)
    assert slot == "sentence" and "never guessed" in question
    fixed = (
        f"An agent may deploy to {tier} only with an elevation granted to it less than 15 "
        "minutes ago in its current session."
    )
    assert f"write: '{fixed}'" in question
    assert read(SLOPIFY, fixed).kind == "elevation"


def test_may_only_with_an_elevation_after_a_comma_is_refused_too() -> None:
    said = (
        "An agent may only restart a service on production, with an elevation granted to it "
        "less than 15 minutes ago in its current session."
    )
    assert questions(SLOPIFY, said)[0][0] == "sentence"


# ---- 1b. "may only <action> if <condition>", "may <action> only if <condition>" ----

CHECKED = "that exact config passed the safety checks"
APPROVED = "two engineers approved it within the last 15 minutes"
ONLY_FORMS = (
    "Agents may only deploy to production {word} {condition}.",
    "Agents may only deploy to production, {word} {condition}.",
    "Agents may deploy to production only {word} {condition}.",
    "Agents may deploy to production, but only {word} {condition}.",
    "Agents may only deploy to production only {word} {condition}.",
    "Agents can only deploy to production {word} {condition}.",
    "Agents can deploy to production only {word} {condition}.",
    "Agents must only deploy to production {word} {condition}.",
    "Agents are only allowed to deploy to production {word} {condition}.",
    "Agents are allowed to deploy to production only {word} {condition}.",
    "Agents are permitted to only deploy to production {word} {condition}.",
)
# "only" at the condition, after the whole action: without the approval the action is denied
STATED_CONDITION = (
    "Agents may deploy to production only {word} {condition}.",
    "Agents can deploy to production only {word} {condition}.",
)


@pytest.mark.parametrize("word", ["if", "when", "after", "once"])
@pytest.mark.parametrize("form", ONLY_FORMS)
@pytest.mark.parametrize(
    ("condition", "kind"), [(CHECKED, "evidence"), (APPROVED, "approval")], ids=["checks", "people"]
)
def test_a_permission_with_an_only_condition_is_refused_with_the_rule_that_compiles(
    condition: str, kind: str, form: str, word: str
) -> None:
    said = form.format(word=word, condition=condition)
    if kind == "approval" and form in STATED_CONDITION:
        rule = read(SLOPIFY, said)
        assert not isinstance(rule, Refusal) and rule.kind == "approval"
        return
    ((slot, question),) = questions(SLOPIFY, said)
    assert slot == "sentence" and "never guessed" in question
    assert "must not <action> on <tiers> unless <condition>" in question
    fixed = f"Agents must not deploy to production unless {condition}."
    assert f"write: '{fixed}'" in question
    rule = read(SLOPIFY, fixed)
    assert not isinstance(rule, Refusal) and rule.kind == kind


@pytest.mark.parametrize(
    "text",
    [
        f"If {CHECKED}, agents may only deploy to production.",
        f"Once {CHECKED}, agents may only deploy to production.",
        f"Only if {CHECKED} may agents deploy to production.",
        f"Agents may deploy to production if and only if {CHECKED}.",
        f"Configurations may only be deployed to production if {CHECKED}.",
        f"Production databases may only be dropped by agents if {APPROVED}.",
        f"Production databases may be dropped by agents only after {APPROVED}.",
        f"Deploys to production are allowed only if {CHECKED}.",
        f"Deploys to production are only allowed if {CHECKED}.",
    ],
)
def test_other_word_orders_of_an_only_condition_are_refused_for_the_same_reason(text: str) -> None:
    ((slot, question),) = questions(SLOPIFY, text)
    assert slot == "sentence" and "never guessed" in question
    assert "must not <action> on <tiers> unless <condition>" in question


def test_an_only_condition_the_gateway_cannot_check_gets_no_filled_in_rule() -> None:
    ((_, question),) = questions(SLOPIFY, "Agents may only deploy to production if it is sunny.")
    assert "never guessed" in question and "sunny" not in question


@pytest.mark.parametrize(
    "text",
    [
        f"Agents may not deploy to production only if {CHECKED}.",
        f"Agents must not deploy to production only when {CHECKED}.",
        f"No agent may deploy to production only after {CHECKED}.",
        f"No agent may only deploy to production if {CHECKED}.",
    ],
)
def test_an_only_condition_on_a_prohibition_is_refused_as_one(text: str) -> None:
    ((slot, question),) = questions(SLOPIFY, text)
    assert slot == "sentence" and "puts a permission's condition on a prohibition" in question


# ---- 2. word forms in a policy set's vocabulary ----


def test_the_core_lexicon_holds_no_word_of_the_guide_domain() -> None:
    lemmas = yaml.safe_load(LEXICON_PATH.read_text(encoding="utf-8"))["lemmas"]
    assert not {"records", "apis", "customers", "sending", "sends"} & set(lemmas)


def test_the_guide_runbook_compiles_with_plurals_and_declared_forms() -> None:
    inputs = load_inputs(ROOT, GUIDE / "runbook.md", GUIDE)
    rules = [read(inputs, c.text) for c in inputs.clauses]
    assert all(not isinstance(r, Refusal) for r in rules)


def test_a_regular_plural_of_an_object_needs_no_entry(tmp_path: Path) -> None:
    inputs = guide_copy(tmp_path)
    rule = read(inputs, "No agent may update customer records.")
    assert not isinstance(rule, Refusal) and list(rule.actions) == ["update_customer"]


def test_a_declared_form_is_read_and_an_undeclared_one_is_named(tmp_path: Path) -> None:
    vocabulary = guide_vocabulary()
    vocabulary["verbs"] = [*vocabulary["verbs"], "erase"]
    vocabulary["actions"]["delete_customer"] = ["delete a customer record", "erase a customer"]
    vocabulary["objects"] = [*vocabulary["objects"], "customer"]
    without = guide_copy(tmp_path / "a", vocabulary)
    ((slot, question),) = questions(without, "No agent may erasing customers.")
    assert slot == "actions"
    assert "'erasing' looks like a form of 'erase'" in question and "forms:" in question
    vocabulary["forms"] = {"erase": ["erases", "erased", "erasing"]}
    declared = guide_copy(tmp_path / "b", vocabulary)
    rule = read(
        declared,
        "Erasing customers requires approval from one engineer, other than the requester, given "
        "within the last 30 minutes.",
    )
    assert not isinstance(rule, Refusal) and list(rule.actions) == ["delete_customer"]


@pytest.mark.parametrize(
    ("forms", "said"),
    [
        ({"erase": ["may"]}, "a word of the core grammar"),
        ({"erase": ["not"]}, "a word of the core grammar"),
        ({"vanish": ["vanishes"]}, "is not one of this set's verbs or object words"),
    ],
)
def test_a_form_never_rewrites_the_grammar(tmp_path: Path, forms: dict, said: str) -> None:
    vocabulary = {**guide_vocabulary(), "verbs": ["call", "send", "erase"], "forms": forms}
    with pytest.raises(BuildError) as caught:
        guide_copy(tmp_path, vocabulary)
    assert "vocabulary.yaml" in str(caught.value) and said in str(caught.value)


def test_a_form_declared_for_two_words_is_an_error() -> None:
    core = yaml.safe_load(LEXICON_PATH.read_text(encoding="utf-8"))
    vocabulary = {"verbs": ["erase", "wipe"], "forms": {"erase": ["zaps"], "wipe": ["zaps"]}}
    with pytest.raises(ValueError, match="two words"):
        parse_lexicon(core, vocabulary)


# ---- 3. a window id that repeats its calendar's name ----

CLOSE = """timezone: Europe/London
windows:
  - id: close-2026-12
    start: "2026-12-29T00:00:00"
    end: "2027-01-03T00:00:00"
"""


def test_a_window_named_like_its_calendar_is_read_as_the_calendar(tmp_path: Path) -> None:
    vocabulary = {**guide_vocabulary(), "calendars": {"close": ["month-end close", "close"]}}
    inputs = guide_copy(tmp_path, vocabulary, **{"close.yaml": CLOSE})
    rule = read(inputs, "During the month-end close, no agent may delete customer records.")
    assert not isinstance(rule, Refusal), rule.render()
    assert rule.kind == "window" and rule.calendar == "close"


# ---- 4. refusal reasons that say what is actually wrong ----


def test_an_argument_qualifier_is_named_as_one() -> None:
    ((slot, question),) = questions(SLOPIFY, "No agent may restart a payment service on staging.")
    assert slot == "actions"
    assert "'restart service' (restart_service) with 'payment' added" in question
    assert "Rules cover whole tools, not argument values" in question


def test_a_limit_on_a_value_is_named_as_one() -> None:
    said = "No agent may write to the database over 500 rows on production."
    assert any("not argument values" in q for _, q in questions(SLOPIFY, said))


def test_a_word_used_as_a_place_says_it_may_be_an_argument() -> None:
    found = questions(SLOPIFY, "No agent may restart a service on itself.")
    assert any("rules cover whole tools, not argument values" in q for _, q in found)


def test_a_note_after_the_rule_is_one_sentence_too_many() -> None:
    ((slot, question),) = questions(
        SLOPIFY, "No agent may drop a database on production. Truncating is fine."
    )
    assert slot == "sentence" and "one rule sentence" in question
    assert "'Truncating is fine.'" in question


def test_when_the_freeze_ends_is_a_calendar_question_not_a_permission() -> None:
    found = questions(SLOPIFY, "When the freeze ends, no agent may deploy to production.")
    assert not any("grants a permission" in q for _, q in found)
    assert any("calendar limits a rule only during its windows" in q for _, q in found)


def test_a_word_outside_the_vocabulary_is_not_taken_for_a_typo() -> None:
    found = dict(questions(SLOPIFY, "No agent may restore a database on production."))
    assert "Did you mean" not in found["actions"]
    assert "'restore' is not in this policy set's vocabulary" in found["actions"]


def test_a_typo_of_a_known_action_is_still_named() -> None:
    found = dict(questions(SLOPIFY, "No agent may delte a production databse."))
    assert "Did you mean 'delete' for 'delte', 'database' for 'databse'?" in found["actions"]


def test_a_spelt_out_number_the_grammar_does_not_read_asks_for_digits() -> None:
    found = dict(
        questions(
            SLOPIFY,
            "Dropping a production database requires approval from twelve engineers, given "
            "within the last 30 minutes.",
        )
    )
    assert "'twelve' is a number word" in found["approvers.count"]
    assert "'12'" in found["approvers.count"] and "approvers" not in found


def test_a_window_stretched_past_its_calendar_is_asked_about() -> None:
    found = dict(
        questions(
            SLOPIFY,
            "During the change freeze and the week after, no agent may deploy to production.",
        )
    )
    assert "'and week after' stretches the calendar's windows" in found["calendar"]
    assert "principal" not in found


# ---- 5. setup messages ----


def test_a_vocabulary_phrase_with_two_meanings_names_the_file(tmp_path: Path) -> None:
    vocabulary = guide_vocabulary()
    vocabulary["actions"]["Read"] = ["delete a customer record"]
    with pytest.raises(BuildError) as caught:
        guide_copy(tmp_path, vocabulary)
    assert "vocabulary.yaml: actions: 'delete a customer record' means two things" in str(
        caught.value
    )


def test_not_inside_the_root_says_what_to_do(tmp_path: Path) -> None:
    with pytest.raises(BuildError) as caught:
        load_inputs(tmp_path, ROOT / "policies" / "slopify-runbook.md", ROOT / "policies")
    assert "run clausewall from a directory that contains them" in str(caught.value)


# ---- 8. the passive obligation, as a noun phrase ----


@pytest.mark.parametrize(
    "said",
    [
        "The deletion of a production database must be approved by two engineers within 30 "
        "minutes.",
        "Deletion of a database on production requires approval from two engineers within 30 "
        "minutes.",
    ],
)
def test_the_deletion_of_a_database_is_deleting_one(said: str) -> None:
    rule = read(SLOPIFY, said)
    assert not isinstance(rule, Refusal), rule.render()
    assert rule.kind == "approval" and list(rule.actions) == ["drop_database"]


# ---- 7. suggest: an action widened to a group is warned about ----


def test_suggest_warns_when_deploy_widens_to_the_deploy_group() -> None:
    rule = read(SLOPIFY, "No agent may deploy to staging.")
    lines = warnings("Agents must not deploy to staging", rule, TIERS, SLOPIFY.catalog)
    assert "WARNING: 'Deploy' is a group; it also covers update_config." in lines
