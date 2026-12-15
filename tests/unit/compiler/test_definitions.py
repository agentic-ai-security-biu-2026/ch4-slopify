"""The shared definitions (council round 7): signed once, bound by hash into each rule using them;
and where a clause stands is bound by the runbook's file name, so a copied folder keeps its
sign-offs."""

import json
import shutil
from pathlib import Path

import pytest

from clausewall.auditcheck.model import AuditCheckInputError
from clausewall.auditcheck.policy import load_policy
from clausewall.catalog import Catalog, Tool
from clausewall.compiler.backtranslate import back_translation_parts
from clausewall.compiler.build import (
    BuildResult,
    compile_runbook,
    load_inputs,
    parse,
    sign_clause,
    sign_definitions,
)
from clausewall.compiler.definitions import (
    DEFINITIONS_FILE,
    definitions_sha256,
    definitions_text,
    rereads,
    uses_definitions,
)
from clausewall.compiler.statement import DEFINITIONS_UNSIGNED, signed_statement
from clausewall.signing import definitions_payload, signoff_payload
from clausewall.sql_statements import DESTRUCTIVE_STATEMENTS

ROOT = Path(__file__).resolve().parents[3]
RUNBOOK = "policies/slopify-runbook.md"
INPUTS = load_inputs(ROOT, ROOT / RUNBOOK, ROOT / "policies")
NOW = "2026-12-14T10:00:00Z"
CLAUSES = ("P1", "P2", "P3a", "P3b", "P4")
SQL_RULES = {"P1", "P2", "P3a"}  # Write / Destructive: they reach db_write and drop_database


def _parts(clause_id: str):  # type: ignore[no-untyped-def]
    rule = parse(INPUTS, next(c for c in INPUTS.clauses if c.id == clause_id))
    return back_translation_parts(
        rule,  # type: ignore[arg-type]
        INPUTS.catalog,
        INPUTS.inventory,
        INPUTS.calendars,
        INPUTS.claims,
    )


def test_the_definitions_say_the_sql_reading_and_how_a_re_read_call_is_decided() -> None:
    text = definitions_text(INPUTS.catalog)
    assert text == definitions_text(INPUTS.catalog)  # a fixed template
    assert all(kind in text for kind in DESTRUCTIVE_STATEMENTS)
    assert "decided against both the tool called and the tool it is evaluated as" in text
    assert "Destructive (within Write) = delete_environment, drop_database" in text


@pytest.mark.parametrize("clause_id", CLAUSES)
def test_only_rules_reaching_sql_bind_the_definitions_and_none_repeats_them(
    clause_id: str,
) -> None:
    parts = _parts(clause_id)
    statement = signed_statement(clause_id, parts)
    assert not any(kind in parts.text for kind in DESTRUCTIVE_STATEMENTS)  # said once, not here
    if clause_id in SQL_RULES:
        assert parts.definitions == definitions_sha256(INPUTS.catalog)
        assert f"  Definitions: {parts.definitions}" in statement
        assert len(parts.sql) == 1 and len(parts.sql[0].split()) < 80
    else:
        assert parts.definitions is None and "Definitions" not in statement


def test_the_definitions_signature_cannot_pass_as_a_clause_sign_off() -> None:
    common = {"status": "approved", "signed_by": "carol", "signed_at": NOW}
    definitions = definitions_payload(definitions_sha256="a" * 64, **common)
    clause = signoff_payload(
        clause_id="P1",
        file="x",
        line=1,
        source_sha256="a" * 64,
        statement_sha256="a" * 64,
        **common,
    )
    assert definitions["type"] != clause["type"]


# ---- the sign-off flow, in a copy of the policy set ----


def _sign_all(root: Path, policies: str = "policies", runbook: str = RUNBOOK) -> None:
    sign_definitions(root, root / runbook, root / policies, "carol", NOW)
    for clause_id in CLAUSES:
        sign_clause(root, root / runbook, root / policies, clause_id, "carol", NOW)


def build(root: Path, policies: str = "policies", runbook: str = RUNBOOK) -> BuildResult:
    return compile_runbook(root, root / runbook, root / policies, root / "out")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copytree(ROOT / "policies", tmp_path / "policies")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLAUSEWALL_SIGNING_KEY", raising=False)
    _sign_all(tmp_path)
    return tmp_path


def test_signed_once_the_bundle_builds_and_the_checker_verifies_it(repo: Path) -> None:
    result = build(repo)
    assert result.bundle_sha256 is not None, [r.problem for r in result.unsigned]
    manifest = json.loads((repo / "out" / "manifest.json").read_text())
    signed = manifest["definitions"]["signoff"]
    assert (
        signed["text_sha256"] == definitions_sha256(INPUTS.catalog)
        and "back_translation" not in signed
    )
    assert len(load_policy(repo / "out", repo / "out.evidence").rules) == len(CLAUSES)


def test_without_the_definitions_signed_only_the_rules_binding_them_are_blocked(
    repo: Path,
) -> None:
    (repo / "policies" / DEFINITIONS_FILE).unlink()
    problems = {r.rule.clause_id: r.problem for r in build(repo).unsigned}
    assert problems == dict.fromkeys(SQL_RULES, DEFINITIONS_UNSIGNED)


@pytest.mark.parametrize(
    ("field", "value", "problem"),
    [
        ("signed_by", "bob", "definitions signature invalid"),
        ("signed_at", "2026-01-01T00:00:00Z", "definitions signature invalid"),
        ("back_translation", "Definitions: nothing\n", "changed since sign-off"),
        ("statement_sha256", "0" * 64, "changed since sign-off"),
        ("signature", None, DEFINITIONS_UNSIGNED),
    ],
)
def test_a_tampered_definitions_sign_off_blocks_the_rules_binding_it(
    repo: Path, field: str, value: object, problem: str
) -> None:
    path = repo / "policies" / DEFINITIONS_FILE
    stored = json.loads(path.read_text())
    path.write_text(json.dumps({**stored, field: value}))
    problems = {r.rule.clause_id: r.problem for r in build(repo).unsigned}
    assert set(problems) == SQL_RULES
    assert all(problem in str(p) for p in problems.values())


def test_the_checker_refuses_a_bundle_whose_definitions_sign_off_was_forged(repo: Path) -> None:
    assert build(repo).bundle_sha256 is not None
    manifest_path = repo / "out" / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["definitions"]["signoff"]["signed_by"] = "bob"
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(AuditCheckInputError, match="definitions signature invalid"):
        load_policy(repo / "out", repo / "out.evidence")
    del manifest["definitions"]
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(AuditCheckInputError, match="not signed into this bundle"):
        load_policy(repo / "out", repo / "out.evidence")


def test_a_changed_catalog_makes_the_definitions_and_the_rules_binding_them_stale(
    repo: Path,
) -> None:
    tools = repo / "policies" / "tools.yaml"
    tools.write_text(tools.read_text().replace("  Report: []\n", "  Report: []\n  Spare: []\n"))
    problems = {r.rule.clause_id: r.problem for r in build(repo).unsigned}
    assert set(problems) >= SQL_RULES


def test_a_copied_policy_folder_keeps_every_sign_off(repo: Path) -> None:
    shutil.copytree(repo / "policies", repo / "elsewhere" / "set")
    result = build(repo, "elsewhere/set", "elsewhere/set/slopify-runbook.md")
    assert result.unsigned == () and result.bundle_sha256 is not None


# ---- which rules bind the definitions, on small catalogs (council round 8 mutation gaps) ----


def _catalog(*tools: tuple[str, str]) -> Catalog:
    """A catalog of ``(tool, resource_arg)``; every tool in group Write."""
    return Catalog(
        version=1,
        groups={"Write": ()},
        tools={
            name: Tool(group="Write", args={arg: "string", "sql": "string"}, resource_arg=arg)
            for name, arg in tools
        },
    )


def test_a_rule_naming_only_the_called_tool_binds_the_definitions() -> None:
    """A rule covering ``db_write`` alone reaches a ``db_write`` call re-read as
    ``drop_database``, so it must bind the definitions (not only one naming the tool it is
    evaluated as)."""
    no_query = _catalog(("db_write", "env"), ("drop_database", "env"))
    assert uses_definitions({"db_write"}, no_query)
    full = _catalog(("db_query", "env"), ("db_write", "env"), ("drop_database", "env"))
    assert uses_definitions({"db_query"}, full)
    assert uses_definitions({"drop_database"}, full)
    assert not uses_definitions({"deploy"}, full)


def test_a_re_read_onto_a_tool_with_another_resource_argument_is_not_possible() -> None:
    """The gateway refuses such a call before any rule, so the definitions do not say it."""
    catalog = _catalog(("db_query", "env"), ("db_write", "env"), ("drop_database", "cluster"))
    assert rereads(catalog) == (("db_query", "db_write"),)
    text = definitions_text(catalog)
    assert "SQL, destructive" not in text and "SQL, write" in text
    assert not uses_definitions({"drop_database"}, catalog)
    assert uses_definitions({"db_write"}, catalog)


def test_the_destructive_kinds_are_signed_one_per_line() -> None:
    """``signoff --definitions --show`` prints what is signed: a list a person can read."""
    lines = definitions_text(INPUTS.catalog).splitlines()
    listed = [line.removeprefix("  - ") for line in lines if line.startswith("  - ")]
    assert listed == list(DESTRUCTIVE_STATEMENTS)
    assert all(len(kind) < 400 for kind in listed)
