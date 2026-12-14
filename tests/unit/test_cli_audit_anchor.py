"""`clausewall audit verify --anchor`: refuse a log behind its anchors (residual R7)."""

import shutil
from pathlib import Path

import pytest

from clausewall.canonical import sha256_json
from clausewall.cli import main
from clausewall.gateway.audit import AuditLog, Stamp, bundle_line, decision_line
from clausewall.gateway.engine import Decision

KEY = "cli-anchor-key-not-secret"
STAMP = Stamp("2026-11-27T07:00:00Z", "real", "b" * 64)


def _allow() -> dict[str, object]:
    return decision_line(
        STAMP, receipt_id="r-0000000000000001", principal="Agent::agent", session_id="s-1",
        tool="get_health", args_sha256=sha256_json({}), resource="Environment::prod-checkout",
        decision=Decision("allow", None, ("baseline",), ()), request_id="0" * 32,
    )  # fmt: skip


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    path = tmp_path / "audit.jsonl"
    writer = AuditLog(path, KEY)
    writer.append(bundle_line(STAMP, ok=True, reason=None))
    for _ in range(3):
        writer.append(_allow())
    return path


def _anchor(path: Path) -> Path:
    return path.with_name(path.name + ".anchors")


def test_verify_with_the_anchor_says_how_far(log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["audit", "verify", str(log), "--anchor", str(_anchor(log))]) == 0
    assert "; anchored up to line 4 (" in capsys.readouterr().out


def test_a_truncated_copy_is_refused_only_with_the_anchor(
    log: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = tmp_path / "copy.jsonl"
    copy.write_bytes(b"".join(log.read_bytes().splitlines(keepends=True)[:2]))
    assert main(["audit", "verify", str(copy)]) == 0  # the chain alone cannot tell
    capsys.readouterr()
    assert main(["audit", "verify", str(copy), "--anchor", str(_anchor(log))]) == 1
    out = capsys.readouterr().out
    assert "the log has 2 lines but was anchored at 4 lines" in out
    assert f"FAILED: {copy} is behind its anchors" in out


def test_an_exported_anchor_still_catches_a_rolled_back_pair(
    log: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    witness = tmp_path / "witness.anchors"
    shutil.copy(_anchor(log), witness)  # the operator's copy, off the gateway host
    log.write_bytes(b"".join(log.read_bytes().splitlines(keepends=True)[:2]))
    _anchor(log).write_bytes(_anchor(log).read_bytes().splitlines(keepends=True)[0])
    assert main(["audit", "verify", str(log), "--anchor", str(_anchor(log))]) == 0  # residual
    assert main(["audit", "verify", str(log), "--anchor", str(witness)]) == 1
    assert "tail was removed" in capsys.readouterr().out


@pytest.mark.parametrize(("content", "message"), [(None, "unreadable"), (b"", "no anchors")])
def test_a_missing_or_empty_anchor_file_fails(
    log: Path, tmp_path: Path, content: bytes | None, message: str,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    anchor = tmp_path / "given.anchors"
    if content is not None:
        anchor.write_bytes(content)
    assert main(["audit", "verify", str(log), "--anchor", str(anchor)]) == 1
    assert message in capsys.readouterr().out
