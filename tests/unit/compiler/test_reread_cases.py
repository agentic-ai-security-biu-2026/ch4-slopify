"""Generated cases for calls the gateway re-reads as another tool (council round 7, HIGH).

A rule that names only ``db_write`` (or only the Read group) must still hold a ``db_write`` the
gateway reads as ``drop_database`` (or a ``db_query`` it reads as ``db_write``). The generator
makes those calls, and they fail against a gateway that decides only the evaluated action.
"""

import json
import re
import shutil
from pathlib import Path

import pytest

from clausewall.bundle import MANIFEST, POLICIES, load_bundle, seal_bundle
from clausewall.canonical import sha256_json
from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler import case_runner
from clausewall.compiler.cases import generate_cases, run_cases
from clausewall.compiler.ir import RULE, load_calendar, load_rule
from clausewall.gateway import engine

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "tests" / "golden" / "bundle"
CATALOG = load_catalog(ROOT / "policies" / "tools.yaml")
INVENTORY = load_inventory(ROOT / "policies" / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(ROOT / "policies" / "freeze.yaml")}
RULES = {p.stem: load_rule(p) for p in sorted((ROOT / "tests" / "golden" / "ir").glob("*.json"))}


def narrowed(clause_id: str, actions: list[str]):
    rule = RULES[clause_id]
    return RULE.validate_python({**rule.model_dump(mode="json"), "actions": actions})


def bundle_with(tmp_path: Path, policy_ids: tuple[str, ...], old: str, new: str):
    """The golden bundle with these policies' action scope rewritten (as the narrowed IR
    emits them)."""
    directory = tmp_path / "bundle"
    shutil.copytree(GOLDEN, directory)
    policies = directory / POLICIES
    blocks = re.split(r"(?=^@id\()", policies.read_text(encoding="utf-8"), flags=re.MULTILINE)
    for policy_id in policy_ids:
        (index,) = [i for i, b in enumerate(blocks) if b.startswith(f'@id("{policy_id}")')]
        assert old in blocks[index]
        blocks[index] = blocks[index].replace(old, new)
    policies.write_text("".join(blocks), encoding="utf-8")
    manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    return load_bundle(directory, seal_bundle(directory, manifest["parameters"]))


def golden():
    manifest = json.loads((GOLDEN / MANIFEST).read_text(encoding="utf-8"))
    return load_bundle(GOLDEN, sha256_json(manifest))


def only_evaluated(bundle, principal, actions, resource, context):
    """The round-7 gateway: Cedar asked only about the action the call was re-read as."""
    return engine.decide(bundle, principal, actions[-1], resource, context)


WRITE = 'action in Slopify::Action::"Write"'
SCENARIOS = {
    "db_write only (elevation)": (
        "P3a",
        ["db_write"],
        ("P3a-elevation-expiry",),
        'action == Slopify::Action::"db_write"',
        {("db_write", "drop_database"), ("db_query", "db_write")},
    ),
    "Read only (freeze)": (
        "P1",
        ["Read"],
        ("P1-change-freeze-black-friday-2026", "P1-change-freeze-year-end-2026"),
        'action in Slopify::Action::"Read"',
        {("db_query", "drop_database"), ("db_query", "db_write")},
    ),
}


BASE = ("P1", "P2", "P3a", "P3b")  # P4 needs the claims table; it covers no SQL tool


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_re_read_cases_pass_and_catch_the_round_7_hole(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clause_id, actions, policy_ids, scope, rereads = SCENARIOS[name]
    rule = narrowed(clause_id, actions)
    rules = [rule if c == clause_id else RULES[c] for c in BASE]
    cases = generate_cases(rules, CATALOG, INVENTORY, CALENDARS)
    mine = [c for c in cases if c.clause_id == clause_id and c.evaluated_as is not None]
    assert {(c.tool, c.evaluated_as) for c in mine} == rereads
    violated = [c for c in mine if "violated" in c.name]
    assert violated and all(c.expect == "deny" and c.blame == (clause_id,) for c in violated)
    bundle = bundle_with(tmp_path, policy_ids, WRITE, scope)
    results = run_cases(bundle, cases)
    assert all(r.passed for r in results), [r.case.name for r in results if not r.passed]

    # the hole: the rule covers the tool called but not the tool it is re-read as
    hole = {c.name for c in violated if c.evaluated_as not in actions}
    assert hole
    monkeypatch.setattr(case_runner, "decide_reread", only_evaluated)
    failed = {r.case.name for r in run_cases(bundle, cases) if not r.passed}
    assert failed == hole


def test_the_real_rules_get_re_read_cases_on_every_tool_they_cover() -> None:
    cases = generate_cases([RULES["P1"], RULES["P2"], RULES["P3a"]], CATALOG, INVENTORY, CALENDARS)
    pairs = {(c.clause_id, c.tool, c.evaluated_as) for c in cases if c.evaluated_as}
    assert pairs == {
        ("P1", "db_write", "drop_database"),
        ("P1", "db_query", "drop_database"),
        ("P1", "db_query", "db_write"),
        ("P2", "db_write", "drop_database"),
        ("P2", "db_query", "drop_database"),
        ("P3a", "db_write", "drop_database"),
        ("P3a", "db_query", "drop_database"),
        ("P3a", "db_query", "db_write"),
    }
    results = run_cases(golden(), cases)
    assert all(r.passed for r in results), [r.case.name for r in results if not r.passed]


def test_combine_is_fail_closed() -> None:
    allow = engine.Decision("allow", None, ("B-agent-write",), ())
    hold = engine.Decision("require_approval", "approval_required", ("P2-two-approvers",), ("P2",))
    deny = engine.Decision("deny", "policy_forbid", ("P3a-elevation-expiry",), ("P3a",))
    assert engine.combine((allow, allow)) == allow
    assert engine.combine((deny, allow)) == deny
    assert engine.combine((allow, hold)) == hold
    assert engine.combine((hold, deny)) == deny
    both = engine.combine((deny, engine.Decision("deny", "policy_forbid", ("P1-x",), ("P1",))))
    assert (both.policy_ids, both.clauses) == (("P1-x", "P3a-elevation-expiry"), ("P1", "P3a"))
    assert engine.combine(()).reason == "evaluation_error"
