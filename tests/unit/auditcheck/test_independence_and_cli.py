"""The checker stands apart from the gateway, verifies the chain itself, and has a CLI."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from clausewall.auditcheck import AuditCheckInputError, check_log
from clausewall.cli import main
from clausewall.gateway.audit import scan_log
from clausewall.signed_link import encode_key

from ...checker_lab import CHECKER_PUBLIC
from .conftest import BUNDLE, EVIDENCE, FREEZE, KEY, PROD, ROOT, History

PACKAGE = ROOT / "clausewall" / "auditcheck"
FORBIDDEN = ("facts", "engine", "claims", "tool_call", "state", "pending")


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_the_checker_imports_nothing_from_the_gateway() -> None:
    imported = set().union(*(_imports(p) for p in PACKAGE.glob("*.py")))
    banned = {f"clausewall.gateway.{name}" for name in FORBIDDEN}
    assert not imported & banned
    assert not {name for name in imported if name.startswith("clausewall.gateway")}


def test_importing_the_checker_loads_no_gateway_module() -> None:
    probe = (
        "import sys, clausewall.auditcheck; "
        "print(sorted(m for m in sys.modules if m.startswith('clausewall.gateway')))"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"


def test_its_own_chain_check_agrees_with_the_gateways(history: History) -> None:
    history.call("get_health", PROD)
    assert scan_log(history.path, KEY).problems == ()
    assert history.check().violations == ()
    lines = history.path.read_bytes().split(b"\n")
    for edit in (lambda b: b.replace(b'"get_health"', b'"db_query"'), lambda b: b + b" "):
        broken = [*lines]
        broken[3] = edit(broken[3])
        history.path.write_bytes(b"\n".join(broken))
        report = history.check()
        theirs = {problem.line for problem in scan_log(history.path, KEY).problems}
        assert 4 in theirs
        assert {v.rule for v in report.violations} == {"log"}
        assert {v.line for v in report.violations} == theirs


def test_a_wrong_key_or_a_partial_line_breaks_the_log(history: History) -> None:
    report = check_log(history.path, b"another-key", BUNDLE, EVIDENCE)
    assert {v.rule for v in report.violations} == {"log"} and not report.ok
    history.path.write_bytes(history.path.read_bytes()[:-5])
    assert any("partial" in v.detail for v in history.check().violations)


def test_unreadable_inputs_raise(tmp_path: Path, history: History) -> None:
    with pytest.raises(AuditCheckInputError):
        check_log(tmp_path / "missing.jsonl", KEY.encode(), BUNDLE, EVIDENCE)
    with pytest.raises(AuditCheckInputError):
        check_log(history.path, KEY.encode(), BUNDLE, tmp_path)  # no IR there


def test_cli_exit_codes(
    history: History, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    args = ["audit", "check", str(history.path), "--bundle", str(BUNDLE)]
    history.call("get_health", PROD)
    assert main(args) == 0
    assert capsys.readouterr().out.startswith("OK — 1 executed tool call(s) re-checked")
    history.at(FREEZE).elevate()
    history.call("restart_service", PROD)
    assert main(args) == 1
    assert "P1" in capsys.readouterr().out
    assert main(["audit", "check", str(history.path) + ".nope"]) == 2
    monkeypatch.delenv("CLAUSEWALL_RECEIPT_KEY")
    assert main(args) == 2


def test_the_cli_verifies_the_checkers_signatures_with_its_pinned_key(
    history: History, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    monkeypatch.delenv("CLAUSEWALL_CHECKER_PUBKEY", raising=False)
    history.call("run_safety_checks", args={"config": {"version": "1"}})
    args = ["audit", "check", str(history.path), "--bundle", str(BUNDLE)]
    assert main(args) == 0
    assert "NOT verified" in capsys.readouterr().out
    assert main([*args, "--checker-key", encode_key(CHECKER_PUBLIC)]) == 0
    assert "NOT verified" not in capsys.readouterr().out
    assert main([*args, "--checker-key", encode_key(b"0" * 32)]) == 1  # signed by another key
    assert "is not signed by the pinned checker key" in capsys.readouterr().out
    assert main([*args, "--checker-key", "nonsense"]) == 2
