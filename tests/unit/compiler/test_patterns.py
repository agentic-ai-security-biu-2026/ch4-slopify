import json
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.clauses import Clause, read_clauses
from clausewall.compiler.ir import RULE, load_calendar
from clausewall.compiler.patterns import LexiconError, check_lexicon, load_lexicon, parse_clause
from clausewall.compiler.validate import validate_rule

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
RUNBOOK = {c.id: c for c in read_clauses(POLICIES / "slopify-runbook.md", ROOT)}


def parse(text: str):
    return parse_clause(Clause("X1", text, "t.md", 1, "0" * 64), CATALOG, INVENTORY, CALENDARS)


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
    rule = parse_clause(RUNBOOK[clause_id], CATALOG, INVENTORY, CALENDARS)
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
        ("4 distinct engineers", "given within the last 1 hour", 4, 1, "hours"),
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
         "'business hours'"),
        ("Agents may restart services on production when necessary.", "condition",
         "'when necessary'"),
        ("Approvals for production deploys must be recent.", "max_age", "'recent'"),
        # a number or unit is missing
        ("Deploys to production require approval.", "approvers", "how many"),
        ("An agent may write on production only with an elevation granted less than 15 ago in "
         "its current session.", "max_age", "number and a unit"),
        ("Elevations granted to agents expire after a while.", "max_age", "'a while'"),
        # distinctness and requester exclusion are never defaulted
        ("Deploys to production require approval from two engineers, neither of whom is the "
         "requester, given within the last 30 minutes.", "approvers.distinct",
         "one engineer approving twice"),
        ("Deploys to production require approval from two different engineers within the last "
         "30 minutes.", "approvers.exclude_requester", "requester"),
        # unknown phrases are named
        ("No agent may reboot the cluster on production during the freeze.", "actions",
         "'reboot cluster'"),
        ("No agent may deploy on qa environment during the freeze.", "resource", "'qa'"),
        ("No contractor may deploy to production during the freeze.", "principal", "'contractor'"),
        ("No agent may deploy to production during the holiday season.", "calendar",
         "'holiday season'"),
        # two shapes, or leftover words
        ("During the freeze, no agent may deploy to production unless it passed the safety "
         "checks.", "sentence", "mixes the window and evidence"),
        ("No agent may deploy to production during the freeze, except for hotfixes.", "sentence",
         "'except"),
        ("Deploys to production require approval from two different engineers, neither of whom "
         "is the requester, given within the last 30 minutes by email.", "sentence", "'by email'"),
        # no shape at all
        ("No agent may drop databases on production.", "sentence", "no supported rule shape"),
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
    lexicon = (ROOT / "clausewall" / "compiler" / "lexicon.yaml").read_text()
    bad = tmp_path / "lexicon.yaml"
    bad.write_text(lexicon.replace("  Write: [", "  Writes: ["))
    with pytest.raises(LexiconError, match="Writes"):
        check_lexicon(load_lexicon(bad), CATALOG, INVENTORY)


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
    original = parse_clause(clause, CATALOG, INVENTORY, CALENDARS)
    result = parse_clause(mutated, CATALOG, INVENTORY, CALENDARS)
    if isinstance(result, Refusal):
        assert result.questions
    else:
        assert validate_rule(result, CATALOG, INVENTORY, CALENDARS) == []
        assert result != original
