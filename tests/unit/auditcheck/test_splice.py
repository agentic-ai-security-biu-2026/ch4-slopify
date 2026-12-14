"""A splice: two logs signed with the same key, one line swapped between them.

Every line of the spliced log is still canonical, correctly hashed and validly signed, and its
``seq`` is right; only ``prev_hash`` gives it away. Both readers must catch it: the gateway's own
``clausewall audit verify`` and the independent checker behind ``clausewall audit check``.
"""

from pathlib import Path

import pytest

from clausewall.auditcheck import check_log
from clausewall.cli import main

from .conftest import BUNDLE, EVIDENCE, KEY, PROD, STAGING, History

SPLICED = 4  # 1 bundle, 2 session decision, 3 session, 4 get_health decision, 5 its result


def _night(path: Path) -> History:
    """A short, well-behaved history; each run differs (fresh session and receipt ids)."""
    history = History(path)
    history.start()
    history.session()
    history.call("get_health", PROD)
    history.call("get_health", STAGING)
    return history


def _spliced(tmp_path: Path) -> Path:
    ours = _night(tmp_path / "ours.jsonl").path.read_bytes().split(b"\n")
    theirs = _night(tmp_path / "theirs.jsonl").path.read_bytes().split(b"\n")
    assert len(ours) == len(theirs) and ours[SPLICED - 1] != theirs[SPLICED - 1]
    spliced = tmp_path / "spliced.jsonl"
    spliced.write_bytes(b"\n".join([*ours[: SPLICED - 1], theirs[SPLICED - 1], *ours[SPLICED:]]))
    return spliced


def test_both_source_logs_are_clean_on_their_own(tmp_path: Path) -> None:
    for name in ("a", "b"):
        report = _night(tmp_path / f"{name}.jsonl").check()
        assert report.violations == () and report.ok


def test_the_checker_rejects_a_line_spliced_from_another_log_with_the_same_key(
    tmp_path: Path,
) -> None:
    spliced = _spliced(tmp_path)
    report = check_log(spliced, KEY.encode(), BUNDLE, EVIDENCE)
    assert not report.ok
    links = {(v.rule, v.line) for v in report.violations if "prev_hash" in v.detail}
    # the spliced line does not follow its predecessor, and its successor does not follow it
    assert links == {("log", SPLICED), ("log", SPLICED + 1)}
    others = [v for v in report.violations if v.rule == "log" and "prev_hash" not in v.detail]
    assert others == []  # hashes, signatures and seq all still hold: only the link catches it


def test_audit_verify_rejects_a_line_spliced_from_another_log_with_the_same_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spliced = _spliced(tmp_path)
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    assert main(["audit", "verify", str(spliced)]) == 1
    out = capsys.readouterr().out
    assert out.count("prev_hash does not match the previous line's hash") == 2
    assert "bad signature" not in out and "hash does not match the line content" not in out
    assert f"FAILED: 2 problems in {spliced}" in out
