"""The shared definitions: signed once, bound by hash into each rule using them;
and where a clause stands is bound by the runbook's file name, so a copied folder keeps its
sign-offs."""

import json
import shutil
from pathlib import Path

import pytest

from clausewall.auditcheck.model import AuditCheckInputError
from clausewall.auditcheck.policy import load_policy
from clausewall.cases.gate import BuildResult, compile_runbook
from clausewall.catalog import Catalog, Tool
from clausewall.compiler.build import load_inputs, parse, sign_clause, sign_definitions
from clausewall.signing import definitions_payload, signoff_payload
from clausewall.signoff_text.backtranslate import back_translation_parts
from clausewall.signoff_text.definitions import (
    DEFINITIONS_FILE,
    covers_reread,
    definitions_sha256,
    definitions_text,
    rereads,
)
from clausewall.signoff_text.statement import DEFINITIONS_UNSIGNED, signed_statement
from clausewall.sql_statements import READ_FUNCTIONS, STATEMENTS_FILE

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
    assert all(statement.sql in text for statement in INPUTS.catalog.statements.values())
    assert all(function.lower() in text for function in READ_FUNCTIONS)
    assert "is evaluated as drop_database on the same environment" in text
    assert "  - delete_environment (env: string) acts on the environment named by env" in text
    assert "  - run_safety_checks (config: object) acts on the platform" in text
    assert "decided against both the tool called and the tool it is evaluated as" in text
    assert "Destructive (within Write) = delete_environment, drop_database" in text


@pytest.mark.parametrize("clause_id", CLAUSES)
def test_every_rule_binds_the_definitions_and_none_repeats_them(
    clause_id: str,
) -> None:
    parts = _parts(clause_id)
    statement = signed_statement(clause_id, parts)
    assert "approved statements" not in parts.text  # said once, not here
    assert parts.definitions == definitions_sha256(INPUTS.catalog)
    assert f"  Definitions: {parts.definitions}" in statement
    assert len(parts.sql) == (1 if clause_id in SQL_RULES else 0)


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


def test_without_the_definitions_signed_every_rule_is_blocked(
    repo: Path,
) -> None:
    (repo / "policies" / DEFINITIONS_FILE).unlink()
    problems = {r.rule.clause_id: r.problem for r in build(repo).unsigned}
    assert problems == dict.fromkeys(CLAUSES, DEFINITIONS_UNSIGNED)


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
    assert set(problems) == set(CLAUSES)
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
    assert set(problems) == set(CLAUSES)


@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        # the gateway would check the rules against "target" and delete "env"
        (
            "tools.yaml",
            "  delete_environment:\n    group: Destructive\n    resource_arg: env\n"
            "    args: {env: string}",
            "  delete_environment:\n    group: Destructive\n    resource_arg: target\n"
            "    args: {env: string, target: string}",
        ),
        ("tools.yaml", "args: {env: string, service: string}", "args: {env: string}"),
        (STATEMENTS_FILE, "cart_id = :cart_id", "owner_id = :cart_id"),
        (STATEMENTS_FILE, "max_length: 500", "max_length: 501"),
        (STATEMENTS_FILE, "[open, pending,", "[open, deleted, pending,"),
    ],
)
def test_a_tool_or_an_approved_statement_changed_after_signing_makes_every_rule_stale(
    repo: Path, file: str, old: str, new: str
) -> None:
    path = repo / "policies" / file
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    result = build(repo)
    assert result.bundle_sha256 is None and not (repo / "out").exists()
    problems = {r.rule.clause_id: str(r.problem) for r in result.unsigned}
    assert set(problems) == set(CLAUSES)
    assert all("stale" in problem for problem in problems.values()), problems


def test_removing_the_approved_statements_makes_every_rule_stale(repo: Path) -> None:
    (repo / "policies" / STATEMENTS_FILE).unlink()
    assert {r.rule.clause_id for r in build(repo).unsigned} == set(CLAUSES)


def test_a_copied_policy_folder_keeps_every_sign_off(repo: Path) -> None:
    shutil.copytree(repo / "policies", repo / "elsewhere" / "set")
    result = build(repo, "elsewhere/set", "elsewhere/set/slopify-runbook.md")
    assert result.unsigned == () and result.bundle_sha256 is not None


# ---- which rules cover a re-read, on small catalogs ----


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


def test_a_rule_naming_only_the_called_tool_covers_the_re_read() -> None:
    """A rule covering ``db_write`` alone reaches a ``db_write`` call re-read as
    ``drop_database``, like one naming the tool it is evaluated as."""
    full = _catalog(("db_query", "env"), ("db_write", "env"), ("drop_database", "env"))
    assert covers_reread({"db_write"}, full)
    assert covers_reread({"drop_database"}, full)
    assert not covers_reread({"db_query"}, full)  # a read is run as a read or refused
    assert not covers_reread({"deploy"}, full)


def test_a_re_read_onto_a_tool_with_another_resource_argument_is_not_possible() -> None:
    """The gateway refuses such a call before any rule, so the definitions do not say it."""
    catalog = _catalog(("db_query", "env"), ("db_write", "env"), ("drop_database", "cluster"))
    assert rereads(catalog) == ()
    text = definitions_text(catalog)
    assert "evaluated as drop_database" not in text and "Re-read calls" not in text
    assert "whatever its SQL, is refused before any rule" in text
    assert not covers_reread({"db_write", "drop_database"}, catalog)


def test_the_tools_and_the_approved_statements_are_signed_one_per_line() -> None:
    """``signoff --definitions --show`` prints what is signed: a list a person can read."""
    lines = definitions_text(INPUTS.catalog).splitlines()
    listed = [line.removeprefix("  - ") for line in lines if line.startswith("  - ")]
    tools, statements = sorted(INPUTS.catalog.tools), sorted(INPUTS.catalog.statements)
    assert [line.split()[0].rstrip(":") for line in listed] == [*tools, *statements]
