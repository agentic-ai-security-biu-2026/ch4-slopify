"""`clausewall audit verify|adopt`: refuse a log behind its anchors (residual R7)."""

import shutil
from pathlib import Path

import pytest

from clausewall.canonical import sha256_json
from clausewall.cli import main
from clausewall.gateway import anchor as anchors
from clausewall.gateway.audit import AuditError, AuditLog, Stamp, bundle_line, decision_line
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
    assert main(["audit", "verify", str(copy), "--no-anchor"]) == 0  # the chain alone cannot tell
    capsys.readouterr()
    assert main(["audit", "verify", str(copy), "--anchor", str(_anchor(log))]) == 1
    out = capsys.readouterr().out
    assert "the log has 2 lines; the anchor at line 4 (" in out
    assert "covers more — the log was truncated or replaced" in out
    assert out.splitlines()[1] == f"FAILED: {copy} is behind its anchors (1 problem)"


def test_the_anchor_file_beside_the_log_is_used_by_default(
    log: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["audit", "verify", str(log)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("OK: 4 lines, head ") and "; anchored up to line 4 (" in out[0]
    assert out[1].startswith(f"anchors: {_anchor(log)} (the gateway's anchor file")
    log.write_bytes(b"".join(log.read_bytes().splitlines(keepends=True)[:2]))
    assert main(["audit", "verify", str(log)]) == 1  # cut in place, anchors beside it: caught
    out = capsys.readouterr().out.splitlines()
    assert out[1] == f"FAILED: {log} is behind its anchors (1 problem)"
    assert main(["audit", "verify", str(log), "--no-anchor"]) == 0  # opted out, and says so
    assert "anchors: not checked (--no-anchor)" in capsys.readouterr().out


def test_without_an_anchor_file_verify_refuses_a_non_empty_log(
    log: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Council round 7: it printed OK and a note, so cutting the log's tail and deleting its
    anchor file verified (exit 0). Now a problem, unless --no-anchor says the chain alone."""
    copy = tmp_path / "copy.jsonl"
    copy.write_bytes(log.read_bytes())
    assert main(["audit", "verify", str(copy)]) == 1
    out = capsys.readouterr().out.splitlines()
    # one plain sentence (council round 8): not "behind its anchors", then "anchors: none at"
    assert len(out) == 1
    assert out[0].startswith(
        f"FAILED: no anchor file for this non-empty log ({_anchor(copy)} is missing)"
    )
    assert main(["audit", "verify", str(copy), "--no-anchor"]) == 0
    assert capsys.readouterr().out.startswith("OK: 4 lines, head ")


def test_a_cut_log_whose_anchor_file_was_deleted_is_refused(
    log: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log.write_bytes(b"".join(log.read_bytes().splitlines(keepends=True)[:2]))
    _anchor(log).unlink()
    assert main(["audit", "verify", str(log)]) == 1
    assert "no anchor file for this non-empty log" in capsys.readouterr().out


def test_an_adopted_log_verifies_again(log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _anchor(log).unlink()
    assert main(["audit", "verify", str(log)]) == 1
    assert main(["audit", "adopt", str(log)]) == 0
    capsys.readouterr()
    assert main(["audit", "verify", str(log)]) == 0
    assert "; anchored up to line 4 (" in capsys.readouterr().out


def test_an_empty_log_without_anchors_fails_like_audit_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Council round 8 (N4): it printed "OK: 0 lines" (exit 0) while `audit check` failed.
    Deleting or emptying both files leaves exactly this, so both commands now refuse it."""
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    empty = tmp_path / "empty.jsonl"
    empty.write_bytes(b"")
    assert main(["audit", "verify", str(empty)]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out == [
        f"FAILED: no anchor file for this empty log ({_anchor(empty)} is missing): deleting or "
        "emptying the log together with its anchor file leaves exactly this, so an empty log "
        "proves nothing. Pass --anchor FILE (a copy kept elsewhere) or --no-anchor to check "
        "the chain alone"
    ]
    assert main(["audit", "check", str(empty)]) == 1
    assert "FAILED: no anchor file for this empty log" in capsys.readouterr().out
    assert main(["audit", "verify", str(empty), "--no-anchor"]) == 0  # opted out, and says so
    assert capsys.readouterr().out.startswith("OK: 0 lines")


def test_an_empty_log_with_its_genesis_anchor_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    empty = tmp_path / "empty.jsonl"
    AuditLog(empty, KEY)  # writes the genesis anchor (0 lines)
    assert main(["audit", "verify", str(empty)]) == 0
    assert capsys.readouterr().out.startswith("OK: 0 lines, head " + "0" * 64)


def test_anchor_and_no_anchor_together_are_refused(log: Path) -> None:
    with pytest.raises(SystemExit):
        main(["audit", "verify", str(log), "--no-anchor", "--anchor", str(_anchor(log))])


def test_the_gateways_anchor_path_is_the_default_for_its_own_log(
    log: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """compose keeps the anchors on another volume: the gateway's env names them."""
    elsewhere = tmp_path / "anchors" / "audit.jsonl.anchors"
    elsewhere.parent.mkdir()
    _anchor(log).rename(elsewhere)
    monkeypatch.setenv("CLAUSEWALL_AUDIT_PATH", str(log))
    monkeypatch.setenv("CLAUSEWALL_AUDIT_ANCHOR_PATH", str(elsewhere))
    log.write_bytes(b"".join(log.read_bytes().splitlines(keepends=True)[:2]))
    assert main(["audit", "verify", str(log)]) == 1
    assert f"anchors: {elsewhere}" in capsys.readouterr().out


def test_adopt_writes_a_first_anchor_once(log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _anchor(log).unlink()  # a log from before anchors, or its anchor file lost
    with pytest.raises(AuditError, match="no anchors"):
        AuditLog(log, KEY)
    assert main(["audit", "adopt", str(log)]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"ADOPTED: {log} as it is (4 lines, head ")
    assert "cannot be detected" in out
    found = anchors.read_anchors(_anchor(log), KEY.encode(), required=True)
    assert [a.line_count for a in found.anchors] == [4] and found.problems == ()
    AuditLog(log, KEY)  # the gateway opens it now
    assert main(["audit", "adopt", str(log)]) == 1  # already anchored: nothing to adopt
    assert "already holds anchor lines" in capsys.readouterr().err


def test_adopt_refuses_a_broken_chain_or_a_bad_anchor_file(
    log: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _anchor(log).write_bytes(b"garbage\n")
    assert main(["audit", "adopt", str(log)]) == 1
    _anchor(log).unlink()
    log.write_bytes(log.read_bytes().replace(b'"allow"', b'"deny"', 1))
    assert main(["audit", "adopt", str(log)]) == 1
    assert not _anchor(log).exists()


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
