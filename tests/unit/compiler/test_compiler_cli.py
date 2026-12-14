"""`clausewall compile` / `signoff` / `test-bundle`, registered on a parser built here."""

import argparse
import json
import shutil
from pathlib import Path

import pytest

from clausewall.bundle import POLICIES, seal_bundle
from clausewall.compiler import build
from clausewall.compiler.backtranslate import STALE
from clausewall.compiler.cli import add_compiler_commands

ROOT = Path(__file__).resolve().parents[3]
RUNBOOK = Path("policies/slopify-runbook.md")


def run(*argv: str) -> int:
    parser = argparse.ArgumentParser(prog="clausewall")
    add_compiler_commands(parser.add_subparsers(dest="command"))
    args = parser.parse_args(argv)
    return args.run(args)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copytree(ROOT / "policies", tmp_path / "policies")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def edit(path: Path, old: str, new: str) -> None:
    path.write_text(path.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")


def test_compile_prints_each_clause_and_the_bundle(repo: Path, capsys) -> None:
    assert run("compile", "--out", "bundle") == 0

    out = capsys.readouterr().out
    assert "P2 (policies/slopify-runbook.md:7): Deleting or recreating" in out
    assert "    Unless: at least 2 different engineers" in out
    assert out.count("sign-off: approved by carol at 2026-12-13T09:00:00Z") == 5
    assert out.splitlines()[-3:-1] == [
        "cases: 242 passed, 0 failed, 0 skipped",
        "IR and cases: bundle.evidence",
    ]
    assert out.splitlines()[-1].startswith("bundle written: bundle, sha256 ")
    assert (repo / "bundle" / "manifest.json").exists()


def test_compile_refusal_exits_1_with_questions(repo: Path, capsys) -> None:
    edit(repo / RUNBOOK, "two different engineers", "enough engineers")

    assert run("compile", "--out", "bundle") == 1

    out = capsys.readouterr().out
    assert "[approvers" in out and "answers:" in out
    assert out.splitlines()[-1] == "NOT BUILT: refused clauses: P2"
    assert not (repo / "bundle").exists()


def test_compile_stale_exits_2(repo: Path, capsys) -> None:
    edit(repo / "policies" / "freeze.yaml", "09:00:00", "10:00:00")

    assert run("compile", "--out", "bundle") == 2
    assert f"P1 ({STALE})" in capsys.readouterr().out
    assert not (repo / "bundle").exists()


def test_a_deleted_signed_clause_exits_2_until_its_signoff_is_removed(repo: Path, capsys) -> None:
    runbook = repo / RUNBOOK  # P4 is the last bullet: no other clause moves
    lines = runbook.read_text(encoding="utf-8").splitlines(keepends=True)
    runbook.write_text("".join(x for x in lines if "**P4**" not in x), encoding="utf-8")

    assert run("compile", "--out", "bundle") == 2
    assert "signed clauses no longer in the runbook: P4" in capsys.readouterr().out
    assert not (repo / "bundle").exists()
    assert run("signoff", "--remove", "P4", "--as", "bob") == 0
    assert "P4" not in json.loads((repo / "policies" / "signoff.json").read_text())
    assert run("compile", "--out", "bundle") == 0


def test_compile_failing_cases_exits_3(repo: Path, capsys, monkeypatch) -> None:
    emit = build.emit_policies
    monkeypatch.setattr(build, "emit_policies", lambda *a: emit(*a).replace('"production"', '"x"'))

    assert run("compile", "--out", "bundle") == 3

    out = capsys.readouterr().out
    assert "❌ P1" in out and out.splitlines()[-1].startswith("NOT BUILT: the bundle fails")
    assert not (repo / "bundle").exists()


def test_test_bundle_exit_codes(repo: Path, capsys) -> None:
    assert run("compile", "--out", "bundle") == 0
    pin = capsys.readouterr().out.split("sha256 ")[-1].strip()

    assert run("test-bundle", "bundle", "--sha256", pin) == 0
    assert capsys.readouterr().out.endswith("242 passed, 0 failed, 0 skipped\n")
    assert run("test-bundle", "bundle") == 0  # pinned by its own manifest
    capsys.readouterr()

    assert run("test-bundle", "bundle", "--sha256", "0" * 64) == 1
    assert "does not match the pin" in capsys.readouterr().out
    assert run("test-bundle", str(ROOT / "tests" / "golden" / "bundle")) == 1
    assert "records no sources" in capsys.readouterr().out
    edit(repo / "policies" / "inventory.yaml", "dev-sandbox", "dev-box")
    assert run("test-bundle", "bundle", "--sha256", pin) == 1
    assert "not built from these files: ['policies/inventory.yaml']" in capsys.readouterr().out


def test_test_bundle_catches_a_hand_edited_resealed_bundle(repo: Path, capsys) -> None:
    assert run("compile", "--out", "bundle") == 0
    capsys.readouterr()
    edit(repo / "bundle" / POLICIES, "fresh_approver_count >= 2", "fresh_approver_count >= 1")
    pin = seal_bundle(repo / "bundle", {"approval_max_age_seconds": 1800})  # keeps rules, sources

    assert run("test-bundle", "bundle", "--sha256", pin) == 3
    assert "❌ P2" in capsys.readouterr().out


def test_signoff_records_exactly_the_current_text(repo: Path, capsys) -> None:
    edit(repo / "policies" / "freeze.yaml", "09:00:00", "10:00:00")

    assert run("signoff", "P1", "--as", "alice") == 0

    out = capsys.readouterr().out
    assert "During a declared change freeze" in out and "2026-11-30T15:00:00Z" in out
    stored = json.loads((repo / "policies" / "signoff.json").read_text())["P1"]
    assert stored["signed_by"] == "alice" and "2026-11-30T15:00:00Z" in stored["back_translation"]
    assert stored["back_translation"] in out.replace("\n    ", "\n")
    assert run("compile", "--out", "bundle") == 0


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (("signoff", "P1", "--as", "agent"), "not an engineer"),
        (("signoff", "P1", "--as", "intruder-1"), "not an engineer"),
        (("signoff", "P9", "--as", "alice"), "no clause 'P9'"),
        (("signoff", "--remove", "P1", "--as", "alice"), "still in"),
        (("signoff", "--remove", "P9", "--as", "alice"), "no sign-off"),
    ],
)
def test_signoff_refuses_bad_signers_and_clauses(repo: Path, capsys, argv, message) -> None:
    assert run(*argv) == 1
    assert message in capsys.readouterr().out


def test_signoff_refuses_a_clause_that_does_not_parse(repo: Path, capsys) -> None:
    before = (repo / "policies" / "signoff.json").read_bytes()
    edit(repo / RUNBOOK, "less than 15 minutes ago", "recently")

    assert run("signoff", "P3a", "--as", "alice") == 1

    assert "does not parse" in capsys.readouterr().out
    assert (repo / "policies" / "signoff.json").read_bytes() == before
