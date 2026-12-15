import json
from pathlib import Path

import pytest
import yaml

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.clauses import Clause, split_clauses
from clausewall.compiler.ir import RULE, load_calendar
from clausewall.compiler.lexicon import parse_lexicon
from clausewall.compiler.patterns import LexiconError, check_lexicon, load_lexicon, parse_clause
from clausewall.compiler.validate import validate_rule

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
RUNBOOK = {
    c.id: c
    for c in split_clauses(
        (POLICIES / "slopify-runbook.md").read_text(encoding="utf-8"), "policies/slopify-runbook.md"
    )
}
SLOPIFY = load_lexicon(vocabulary=POLICIES / "vocabulary.yaml")


def parse_with(clause: Clause):
    return parse_clause(clause, CATALOG, INVENTORY, CALENDARS, lexicon=SLOPIFY)


def parse(text: str):
    return parse_with(Clause("X1", text, "t.md", 1, "0" * 64))


def compiled(text: str):
    rule = parse(text)
    assert not isinstance(rule, Refusal), rule.render()
    assert validate_rule(rule, CATALOG, INVENTORY, CALENDARS) == []
    return rule


def refused(text: str, slot: str, phrase: str) -> None:
    result = parse(text)
    assert isinstance(result, Refusal), f"compiled: {result}"
    matching = [q for q in result.questions if q.slot == slot]
    assert matching, result.render()
    assert phrase.lower() in matching[0].question.lower(), result.render()


@pytest.mark.parametrize("clause_id", sorted(RUNBOOK))
def test_runbook_clause_parses_to_its_golden_ir(clause_id: str) -> None:
    golden = json.loads((ROOT / "tests" / "golden" / "ir" / f"{clause_id}.json").read_text())
    rule = parse_with(RUNBOOK[clause_id])
    assert rule == RULE.validate_python(golden)


# ---- variations: the parser is a grammar, not five sentences ----


@pytest.mark.parametrize(
    ("text", "actions", "tiers", "principal"),
    [
        ("During a declared change freeze, no agent may deploy to staging.",
         ("Deploy",), ("staging",), "agent"),
        ("No agent may deploy to production during a declared change freeze.",
         ("Deploy",), ("production",), "agent"),
        ("During the freeze, no agent may restart services or drop_database on production or "
         "staging.", ("restart_service", "drop_database"), ("production", "staging"), "agent"),
        ("During a change freeze, no one may perform any write action on prod.",
         ("Write",), ("production",), "anyone"),
        ("During a declared change freeze, no configuration may be deployed to development.",
         ("Deploy",), ("development",), "anyone"),
    ],
)  # fmt: skip
def test_window_variations(text: str, actions: tuple, tiers: tuple, principal: str) -> None:
    rule = compiled(text)
    assert (rule.kind, rule.calendar, rule.principal) == ("window", "freeze", principal)
    assert (rule.actions, rule.resource.tiers) == (actions, tiers)


@pytest.mark.parametrize(
    ("approvers", "age", "count", "value", "unit"),
    [
        ("two different engineers", "given within the last 30 minutes", 2, 30, "minutes"),
        ("three different engineers", "within the last 10 minutes", 3, 10, "minutes"),
        ("3 distinct engineers", "given within the last 1 hour", 3, 1, "hours"),
        ("one engineer", "within the last 90 seconds", 1, 90, "seconds"),
    ],
)
def test_approval_variations(approvers: str, age: str, count: int, value: int, unit: str) -> None:
    rule = compiled(f"Deleting a staging environment requires approval from {approvers}, "
                    f"neither of whom is the requester, {age}.")  # fmt: skip
    assert rule.actions == ("delete_environment",)
    assert rule.resource.tiers == ("staging",)
    assert (rule.approvers.count, rule.approvers.distinct) == (count, True)
    assert (rule.max_age.value, rule.max_age.unit) == (value, unit)


def test_elevation_and_evidence_variations() -> None:
    rule = compiled(
        "An agent may update the config on staging or production only with an "
        "elevation granted less than 5 minutes ago in its current session."
    )
    assert (rule.kind, rule.actions, rule.max_age.value) == ("elevation", ("update_config",), 5)
    assert rule.resource.tiers == ("staging", "production")
    rule = compiled("No agent may deploy on any environment unless it passed the safety checks.")
    assert (rule.kind, rule.principal, rule.resource) == ("evidence", "agent", "any")


# ---- refusals ----


@pytest.mark.parametrize(
    ("text", "slot", "phrase"),
    [
        # a required slot is absent
        ("Elevated permissions granted to an agent expire after 15 minutes and are revoked when "
         "the session ends.", "actions", "which actions require a fresh elevation"),
        ("Elevated permissions granted to an agent expire after 15 minutes and are revoked when "
         "the session ends.", "resource", "which environments"),
        ("During a declared change freeze, no agent may deploy.", "resource", "which environments"),
        # vague words
        ("Big changes need approval.", "actions", "'big'"),
        ("Sensitive data may not be read on production.", "actions", "'sensitive'"),
        ("Deploys to production need appropriate approval.", "approvers", "'appropriate'"),
        ("Deploys to production require approval from a senior engineer.", "approvers.role",
         "'senior'"),
        ("Deploys to production require approval from a manager.", "approvers.role", "'manager'"),
        ("No agent may deploy to production during business hours.", "calendar",
         "'during business hour'"),
        ("Agents may restart services on production when necessary.", "condition",
         "'when necessary'"),
        ("Approvals for production deploys must be recent.", "max_age", "'recent'"),
        # a number or unit is missing
        ("Deploys to production require approval.", "approvers", "how many"),
        ("An agent may write on production only with an elevation granted less than 15 ago in "
         "its current session.", "max_age", "number and a unit"),
        ("Elevations granted to agents expire after a while.", "max_age", "'a while'"),
        # a number, a role or a recency is never defaulted (distinctness and the requester
        # exclusion are: see test_approver_defaults_are_recorded_as_assumed)
        ("Deploys to production require approval from engineers within the last 30 minutes.",
         "approvers.count", "how many"),
        ("Deploys to production require two approvals within the last 30 minutes.",
         "approvers.role", "which role"),
        ("Deploys to production require two engineer approvals.", "max_age", "how recent"),
        # unknown phrases are named
        ("No agent may reboot the cluster on production during the freeze.", "actions",
         "'reboot cluster'"),
        ("No agent may deploy on qa environment during the freeze.", "resource", "'qa'"),
        ("No contractor may deploy to production during the freeze.", "principal", "'contractor'"),
        ("No agent may deploy to production during the holiday season.", "calendar",
         "'holiday season'"),
        # two shapes, or leftover words
        ("During the freeze, no agent may deploy to production unless it passed the safety "
         "checks.", "sentence", "limits a rule to a calendar window and also lifts it by evidence"),
        ("No agent may deploy to production during the freeze, except for hotfixes.", "sentence",
         "'except"),
        ("Deploys to production require approval from two different engineers, neither of whom "
         "is the requester, given within the last 30 minutes by email.", "sentence", "'by email'"),
        # no shape at all: the closest one is named, with what it still needs
        ("Agents may drop databases on production.", "sentence", "grants a permission"),
        ("Agent-generated code must be scanned before execution.", "sentence",
         "records no scan results"),
        ("Production deploys need a human sign-off.", "sentence", "no supported rule shape"),
        ("Engineers approve production deploys.", "sentence", "closest: the approval shape"),
        # validator problems become questions too
        ("Deploys to production require approval from two different agents, neither of whom is "
         "the requester, given within the last 30 minutes.", "approvers.role", "never approve"),
        ("No agent may report status on production unless the gateway recorded it as executed.",
         "resource", "never target an environment"),
    ],
)  # fmt: skip
def test_refusals(text: str, slot: str, phrase: str) -> None:
    refused(text, slot, phrase)


def test_refusal_hints_enumerate_answers() -> None:
    result = parse("Big changes need approval.")
    hints = {q.slot: q.hint for q in result.questions}
    assert {"Write", "Destructive", "drop_database"} <= set(hints["actions"])
    assert {"production", "staging", "development"} <= set(hints["resource"])
    assert result.render().startswith("X1 (t.md:1) refused: Big changes need approval.")


def test_lexicon_cannot_point_at_unknown_names(tmp_path: Path) -> None:
    vocabulary = (POLICIES / "vocabulary.yaml").read_text()
    bad = tmp_path / "vocabulary.yaml"
    bad.write_text(vocabulary.replace("  Write: [", "  Writes: ["))
    with pytest.raises(LexiconError, match="Writes"):
        check_lexicon(load_lexicon(vocabulary=bad), CATALOG, INVENTORY)


# ---- honesty: deleting a content-bearing phrase never yields the original rule ----


@pytest.mark.parametrize(
    ("clause_id", "phrase"),
    [
        ("P1", "During a declared change freeze, "),
        ("P1", " write"),
        ("P1", " on the production environment"),
        ("P2", " production"),
        ("P2", " two"),
        ("P2", " different"),
        ("P2", ", neither of whom is the requester"),
        ("P2", " 30"),
        ("P3a", " less than 15 minutes ago"),
        ("P3a", " in its current session"),
        ("P3a", " on production"),
        ("P3b", " exact"),
        ("P3b", " to production"),
        ("P4", " not"),
    ],
)
def test_deleting_a_phrase_changes_the_result(clause_id: str, phrase: str) -> None:
    clause = RUNBOOK[clause_id]
    assert phrase in clause.text
    mutated = Clause(clause.id, clause.text.replace(phrase, "", 1), clause.file, clause.line,
                     clause.sha256)  # fmt: skip
    original = parse_with(clause)
    result = parse_with(mutated)
    if isinstance(result, Refusal):
        assert result.questions
    else:
        assert validate_rule(result, CATALOG, INVENTORY, CALENDARS) == []
        assert result != original


# ---- the unconditional prohibition ----


@pytest.mark.parametrize(
    ("text", "principal", "actions", "resource"),
    [
        ("No agent may drop databases on production.", "agent", ("drop_database",),
         {"tiers": ("production",)}),
        ("No agent may delete the production environment.", "agent", ("delete_environment",),
         {"tiers": ("production",)}),
        ("Agents must not restart services on staging or production.", "agent",
         ("restart_service",), {"tiers": ("staging", "production")}),
        ("Dropping databases on production is forbidden for agents.", "agent",
         ("drop_database",), {"tiers": ("production",)}),
        ("Deploys to development are prohibited.", "anyone", ("Deploy",),
         {"tiers": ("development",)}),
        ("No one may report status.", "anyone", ("Report",), "any"),
    ],
)  # fmt: skip
def test_prohibition_variations(text: str, principal: str, actions: tuple, resource) -> None:
    rule = compiled(text)
    assert (rule.kind, rule.effect, rule.principal, rule.actions) == (
        "prohibition",
        "deny",
        principal,
        actions,
    )
    expected = resource if resource == "any" else rule.resource.model_validate(resource)
    assert rule.resource == expected


# ---- "without": the negative forms ask for the same slots as the positive ones ----


def test_without_approval_compiles_to_the_approval_rule_for_agents() -> None:
    rule = compiled(
        "No agent may delete or recreate production environments or databases without approval "
        "from two different engineers, neither of whom is the requester, given within the last "
        "30 minutes."
    )
    p2 = parse_with(RUNBOOK["P2"])
    assert (rule.kind, rule.principal) == ("approval", "agent")  # P2 says anyone
    assert (rule.actions, rule.resource, rule.approvers, rule.max_age) == (
        p2.actions,
        p2.resource,
        p2.approvers,
        p2.max_age,
    )


def test_without_elevation_compiles_to_the_elevation_rule() -> None:
    rule = compiled(
        "No agent may perform a write action on production without an elevation granted to it "
        "less than 15 minutes ago in its current session."
    )
    p3a = parse_with(RUNBOOK["P3a"])
    assert rule.model_dump(exclude={"source", "clause_id"}) == p3a.model_dump(
        exclude={"source", "clause_id"}
    )


@pytest.mark.parametrize(
    ("text", "slot", "phrase"),
    [
        ("No agent may drop production databases without approval from two engineers.",
         "max_age", "how recent"),
        ("No agent may drop production databases without approval.", "approvers", "how many"),
        ("No agent may drop production databases without explicit approval from one engineer, "
         "other than the requester, given within the last 5 minutes.", "sentence",
         "'explicit' before 'approval'"),
        ("No agent may write on production without an elevation in its current session.",
         "max_age", "how recent"),
        ("No agent may write on production without an elevation granted 5 minutes ago.",
         "session_bound", "current session"),
        ("No agent may write on production without step-up auth in the last 5 minutes.",
         "condition", "closest fact it has is an elevation"),
        ("No agent may write on production without a ticket.", "sentence", "is neither"),
        ("Agents may write on production without approval from one engineer, other than the "
         "requester, given within the last 5 minutes.", "sentence",
         "grants a permission (an exemption)"),
    ],
)  # fmt: skip
def test_without_refusals_ask_the_specific_question(text: str, slot: str, phrase: str) -> None:
    refused(text, slot, phrase)


# ---- coordination and the requester exclusion are parsed, not stored verbatim ----

P2_VARIANTS = [
    "Deleting or recreating a production database or environment requires approval from two "
    "different engineers, neither of whom is the requester, given within the last 30 minutes.",
    "Recreating or deleting a production environment or database requires approval from two "
    "different engineers, neither of whom is the requester, given within the last 30 minutes.",
    "Deleting and recreating production environments and databases requires approval from two "
    "different engineers, neither of whom is the requester, given within the last 30 minutes.",
    "Recreating, or deleting a production database, or environment requires approval from two "
    "different engineers, neither of whom is the requester, given within the last 30 minutes.",
    "Deleting or recreating a production environment or database requires approval from two "
    "different engineers other than the requester given within the last 30 minutes.",
    "Deleting or recreating a production environment or database requires approval from two "
    "different engineers who is not the requester, within the last 30 minutes.",
    "Deleting or recreating a production environment or database requires approval from two "
    "different engineers none of whom is the requester given within the last 30 minutes.",
]


@pytest.mark.parametrize("text", P2_VARIANTS, ids=range(len(P2_VARIANTS)))
def test_p2_reworded_means_p2(text: str) -> None:
    p2 = parse_with(RUNBOOK["P2"])
    rule = compiled(text)
    assert rule.model_dump(exclude={"source", "clause_id"}) == p2.model_dump(
        exclude={"source", "clause_id"}
    )


@pytest.mark.parametrize(
    ("phrase", "actions"),
    [
        ("drop or delete databases", ("drop_database",)),
        ("delete environments or databases", ("delete_environment", "drop_database")),
        ("delete or recreate environments", ("delete_environment", "recreate_environment")),
        ("deploy or drop a database", ("Deploy", "drop_database")),
        ("restart services, drop_database, or deploy", ("restart_service", "drop_database",
                                                         "Deploy")),
    ],
)  # fmt: skip
def test_coordinated_actions_distribute(phrase: str, actions: tuple) -> None:
    assert compiled(f"No agent may {phrase} on production.").actions == actions


@pytest.mark.parametrize(
    ("phrase", "named"),
    [
        ("delete, recreate, or drop a database", "'recreate database'"),
        ("delete or reboot environments", "'reboot environment'"),
        ("or delete databases", "'or delete database'"),
    ],
)
def test_a_coordination_with_an_unknown_pair_names_it(phrase: str, named: str) -> None:
    refused(f"No agent may {phrase} on production.", "actions", named)


def test_two_complete_readings_that_differ_are_asked_about() -> None:
    core = yaml.safe_load((ROOT / "clausewall" / "compiler" / "lexicon.yaml").read_text())
    vocabulary = {
        "verbs": ["write", "deploy"],
        "objects": ["config"],
        "actions": {"Write": ["write"], "Deploy": ["deploy a config"],
                    "restart_service": ["write a config"]},
    }  # fmt: skip
    lexicon = parse_lexicon(core, vocabulary)
    clause = Clause("X1", "No agent may write or deploy a config on production.", "t", 1, "0" * 64)
    result = parse_clause(clause, CATALOG, INVENTORY, CALENDARS, lexicon=lexicon)
    assert isinstance(result, Refusal)
    (question,) = [q for q in result.questions if q.slot == "actions"]
    assert "can be read as" in question.question and "Which is meant" in question.question


def test_the_vocabulary_cannot_redefine_the_core(tmp_path: Path) -> None:
    core = yaml.safe_load((ROOT / "clausewall" / "compiler" / "lexicon.yaml").read_text())
    with pytest.raises(LexiconError, match="redefines core"):
        parse_lexicon(core, {"tiers": {"production": ["qa"]}})
    with pytest.raises(LexiconError, match="means two things"):
        parse_lexicon(core, {"verbs": ["drop"], "objects": ["database"],
                             "actions": {"Write": ["drop a database"],
                                         "Read": ["drop databases"]}})  # fmt: skip


@pytest.mark.parametrize(
    "text",
    [
        "Deploys to production require approval from two engineers, neither of whom is the "
        "requester, given within the last 30 minutes.",
        "Deploys to production require approval from two different engineers within the last "
        "30 minutes.",
        "Deploys to production require approval from two engineers within 30 minutes.",
        "Deploys to production require two engineer approvals within 30 minutes.",
        "Deploys to production require 2 approvals from engineers within the last 30 minutes.",
        "Deploys to production require approvals from two engineers within 30 minutes.",
    ],
)
def test_approver_defaults_are_recorded_as_assumed(text: str) -> None:
    """The gateway counts each approver once and never the requester; a rule that does not say
    so still means it, and the IR records the filled-in approvers as an assumption."""
    rule = compiled(text)
    stated = compiled(
        "Deploys to production require approval from two different engineers, neither of whom "
        "is the requester, given within the last 30 minutes."
    )
    # no one is named (anyone), and "deploy" is the group Deploy (deploy and update_config)
    assert stated.assumed == ("principal", "actions")
    # "within 30 minutes" is "within the last 30 minutes": the same age, so not assumed
    assert list(rule.assumed) == ["principal", "actions", "approvers"]
    assert rule.model_copy(update={"assumed": ()}) == stated.model_copy(update={"assumed": ()})


def test_one_approver_with_no_requester_exclusion_is_assumed_too() -> None:
    rule = compiled("Deploys to production require approval from one engineer within 5 minutes.")
    assert rule.approvers.count == 1
    assert rule.assumed == ("principal", "actions", "approvers")
