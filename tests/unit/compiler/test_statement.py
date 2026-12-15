"""The signed statement (summary, assumed lines, detail by hash) and its Ed25519 sign-off."""

import argparse
import base64
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from clausewall.cases.gate import BuildResult, compile_runbook
from clausewall.cli_compile import add_compiler_commands
from clausewall.compiler.build import BuildError, load_inputs, parse, sign_clause, sign_definitions
from clausewall.signing import KEYS_FILE, lab_key_path
from clausewall.signoff_text.backtranslate import DETAIL_HEAD, back_translation_parts
from clausewall.signoff_text.statement import (
    BOUND_HEAD,
    UNSIGNED,
    signature_problem,
    signed_statement,
)

ROOT = Path(__file__).resolve().parents[3]
RUNBOOK = "policies/slopify-runbook.md"
INPUTS = load_inputs(ROOT, ROOT / RUNBOOK, ROOT / "policies")
NOW = "2026-12-14T10:00:00Z"


def _parts(clause_id: str):  # type: ignore[no-untyped-def]
    rule = parse(INPUTS, next(c for c in INPUTS.clauses if c.id == clause_id))
    assert not isinstance(rule, Exception) and hasattr(rule, "clause_id")
    return rule, back_translation_parts(
        rule,  # type: ignore[arg-type]
        INPUTS.catalog,
        INPUTS.inventory,
        INPUTS.calendars,
        INPUTS.claims,
    )


def build(root: Path) -> BuildResult:
    return compile_runbook(root, root / RUNBOOK, root / "policies", root / "out")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copytree(ROOT / "policies", tmp_path / "policies")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLAUSEWALL_SIGNING_KEY", raising=False)
    return tmp_path


def run(*argv: str) -> int:
    parser = argparse.ArgumentParser(prog="clausewall")
    add_compiler_commands(parser.add_subparsers(dest="command"))
    args = parser.parse_args(argv)
    return int(args.run(args))


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


@pytest.mark.parametrize("clause_id", ["P1", "P2", "P3a", "P3b", "P4"])
def test_the_statement_is_the_head_and_the_detail_by_hash(clause_id: str) -> None:
    _, parts = _parts(clause_id)
    statement = signed_statement(clause_id, parts).splitlines()
    assert len(statement) <= 14  # read in one screen, whatever the detail's length
    assert statement[: len(parts.head)] == list(parts.head)
    assert statement[len(parts.head)] == BOUND_HEAD.format(clause=clause_id)
    assert DETAIL_HEAD not in statement
    assert parts.text.startswith("\n".join(parts.head) + "\n" + DETAIL_HEAD + "\n")
    labels = [line.split(":")[0].strip() for line in statement[len(parts.head) + 1 :]]
    expected = ["Detail", *(["Claims table"] if parts.claims else [])]
    assert labels == [*expected, *(["Definitions"] if parts.definitions else [])]


def test_p4_reads_in_a_dozen_lines_and_binds_its_claims_table() -> None:
    _, parts = _parts("P4")
    statement = signed_statement("P4", parts)
    assert len(parts.text.split()) > 1500 and len(statement.split()) < 150
    assert parts.claims and set(parts.claims) <= set(parts.detail)
    shorter = replace(parts, detail=parts.detail[:-2], claims=parts.claims[:-1])
    changed = signed_statement("P4", shorter).splitlines()
    same = statement.splitlines()
    moved = [a.split(":")[0].strip() for a, b in zip(same, changed, strict=True) if a != b]
    assert moved == ["Detail", "Claims table"]  # both hashes, and no words


def test_signing_records_a_signature_the_build_verifies(repo: Path) -> None:
    signed = sign_clause(repo, repo / RUNBOOK, repo / "policies", "P2", "alice", NOW)
    assert signed.statement in signed.text or signed.statement.startswith(
        signed.text.split(DETAIL_HEAD)[0]
    )
    stored = json.loads((repo / "policies" / "signoff.json").read_text())["P2"]
    assert stored["signed_by"] == "alice" and stored["signature"]["alg"] == "ed25519"
    result = build(repo)
    assert result.bundle_sha256 is not None
    manifest = json.loads((repo / "out" / "manifest.json").read_text())
    assert manifest["rules"]["P2"]["signoff"]["signature"] == stored["signature"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda s: s["P1"].update(signature=None), UNSIGNED),
        (lambda s: s["P1"].update(statement_sha256=None), UNSIGNED),
        (lambda s: s["P1"].update(signed_by="bob"), "signature invalid"),
        (lambda s: s["P1"].update(signed_at="2026-01-01T00:00:00Z"), "signature invalid"),
        (lambda s: s["P1"]["signature"].update(value=s["P3a"]["signature"]["value"]), "invalid"),
        (lambda s: s["P1"].update(statement_sha256="0" * 64), "stale: the signed statement"),
    ],
)
def test_a_tampered_signoff_is_refused(repo: Path, change, problem: str) -> None:  # type: ignore[no-untyped-def]
    path = repo / "policies" / "signoff.json"
    store = json.loads(path.read_text())
    change(store)
    path.write_text(json.dumps(store), encoding="utf-8")
    result = build(repo)
    assert result.bundle_sha256 is None
    assert [r.rule.clause_id for r in result.unsigned] == ["P1"]
    assert problem in str(result.unsigned[0].problem)


def test_without_the_key_file_nothing_verifies(repo: Path) -> None:
    (repo / "policies" / KEYS_FILE).unlink()
    result = build(repo)
    assert result.bundle_sha256 is None and len(result.unsigned) == 5
    assert "no engineer public keys" in str(result.unsigned[0].problem)
    with pytest.raises(BuildError, match="no key to sign with"):
        sign_clause(repo, repo / RUNBOOK, repo / "policies", "P1", "alice", NOW)


def test_the_key_file_holds_inventory_engineers_and_no_disguised_lab_key(repo: Path) -> None:
    keys = repo / "policies" / KEYS_FILE
    _edit(keys, "\nlab: true\n", "\nlab: false\n")
    with pytest.raises(BuildError, match="lab keys whose private halves are published"):
        build(repo)
    _edit(keys, "\nlab: false\n", "\nlab: true\n")
    _edit(keys, "  carol:", "  mallory:")
    with pytest.raises(BuildError, match="not engineers in the inventory: mallory"):
        build(repo)


def test_a_real_key_signs_and_a_lab_key_is_then_refused(repo: Path, tmp_path: Path) -> None:
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    (tmp_path / "carol.pem").write_bytes(pem)
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    keys = repo / "policies" / KEYS_FILE
    keys.write_text(
        f"lab: false\ned25519:\n  carol: {base64.b64encode(public).decode()}\n", encoding="utf-8"
    )
    with pytest.raises(BuildError, match="no private key for carol"):
        sign_clause(repo, repo / RUNBOOK, repo / "policies", "P1", "carol", NOW)
    with pytest.raises(BuildError, match="not the key pinned for carol"):
        sign_clause(
            repo, repo / RUNBOOK, repo / "policies", "P1", "carol", NOW, lab_key_path("carol")
        )
    for clause in ("P1", "P2", "P3a", "P3b", "P4"):
        sign_clause(
            repo, repo / RUNBOOK, repo / "policies", clause, "carol", NOW, tmp_path / "carol.pem"
        )
    with pytest.raises(BuildError, match="not the key pinned for carol"):
        sign_definitions(
            repo, repo / RUNBOOK, repo / "policies", "carol", NOW, lab_key_path("carol")
        )
    sign_definitions(repo, repo / RUNBOOK, repo / "policies", "carol", NOW, tmp_path / "carol.pem")
    result = build(repo)
    assert result.bundle_sha256 is not None
    manifest = json.loads((repo / "out" / "manifest.json").read_text())
    assert manifest["engineer_keys"]["lab"] is False


def test_signature_problem_of_a_pending_rule_is_signoff_problems_to_report() -> None:
    rule, parts = _parts("P1")
    assert signature_problem(rule, signed_statement("P1", parts), INPUTS.keys) is None


def test_the_cli_shows_the_statement_and_the_detail_on_request(repo: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert run("signoff", "P4", "--show") == 0
    shown = capsys.readouterr().out
    assert "Statement to sign:" in shown and "Claims table: " in shown
    assert "all_good (outcome)" not in shown and "Sign-off now: approved by carol" in shown
    assert run("signoff", "P4", "--show", "--full") == 0
    assert "all_good (outcome)" in capsys.readouterr().out
    assert run("signoff", "P4") == 1
    assert "--as <engineer>" in capsys.readouterr().out
    assert run("signoff", "P4", "--as", "bob") == 0
    out = capsys.readouterr().out
    assert "Signed statement:" in out and "all_good (outcome)" not in out
    assert "with Ed25519" in out
