"""The checker's own anchor check (clausewall/auditcheck/anchor.py, residual R7)."""

import json
from pathlib import Path

import pytest

from clausewall.auditcheck import AuditCheckInputError, check_log
from clausewall.cli import main
from clausewall.gateway import anchor as gateway_anchor
from clausewall.gateway.audit import scan_log

from .conftest import BUNDLE, EVIDENCE, KEY, PROD, History


def _anchor(history: History) -> Path:
    return history.path.with_name(history.path.name + ".anchors")


def _check(history: History, anchor: Path | None) -> object:
    return check_log(history.path, KEY.encode(), BUNDLE, EVIDENCE, anchor)


@pytest.fixture
def ran(history: History) -> History:
    history.call("get_health", PROD)
    history.call("get_health", PROD)
    history.log.checkpoint()
    return history


def test_an_honest_log_passes_and_says_how_far_it_is_anchored(ran: History) -> None:
    report = check_log(ran.path, KEY.encode(), BUNDLE, EVIDENCE, _anchor(ran))
    assert report.ok and report.checked == 2
    lines = len(scan_log(ran.path, KEY).lines)
    assert any(f"up to line {lines} of {lines}" in item for item in report.unchecked)


def test_without_an_anchor_the_residual_is_listed(ran: History) -> None:
    report = check_log(ran.path, KEY.encode(), BUNDLE, EVIDENCE)
    assert report.ok and any("--anchor" in item for item in report.unchecked)


def _truncate(history: History, keep: int) -> None:
    lines = history.path.read_bytes().splitlines(keepends=True)
    history.path.write_bytes(b"".join(lines[:keep]))


@pytest.mark.parametrize("keep", [1, 2, -1])
def test_a_truncated_log_is_a_log_violation(ran: History, keep: int) -> None:
    _truncate(ran, keep)
    report = check_log(ran.path, KEY.encode(), BUNDLE, EVIDENCE, _anchor(ran))
    assert not report.ok and report.checked == 0
    assert {v.rule for v in report.violations} == {"log"}
    assert any("tail was removed" in v.detail for v in report.violations)


def test_a_replaced_log_is_a_log_violation(ran: History, tmp_path: Path) -> None:
    other = History(tmp_path / "other" / "audit.jsonl")
    other.start()
    for _ in range(5):
        other.call("get_health", PROD)
    ran.path.write_bytes(other.path.read_bytes())
    report = check_log(ran.path, KEY.encode(), BUNDLE, EVIDENCE, _anchor(ran))
    assert any("the log was replaced" in v.detail for v in report.violations)


@pytest.mark.parametrize(
    ("content", "detail"),
    [
        (b"", "holds no anchors"),
        (b"garbage\n", "not a canonical JSON object"),
        (b'{"kind"', "partial"),
    ],
)
def test_a_bad_anchor_file_is_a_log_violation(ran: History, content: bytes, detail: str) -> None:
    _anchor(ran).write_bytes(content)
    report = check_log(ran.path, KEY.encode(), BUNDLE, EVIDENCE, _anchor(ran))
    assert any(detail in v.detail for v in report.violations) and not report.ok


def test_a_forged_anchor_is_a_log_violation(ran: History) -> None:
    raw = _anchor(ran).read_bytes().splitlines()[0]
    record = json.loads(raw)
    record["line_count"] = 1
    _anchor(ran).write_bytes(json.dumps(record, sort_keys=True, separators=(",", ":")).encode())
    _anchor(ran).write_bytes(_anchor(ran).read_bytes() + b"\n")
    report = check_log(ran.path, KEY.encode(), BUNDLE, EVIDENCE, _anchor(ran))
    assert any("bad signature" in v.detail for v in report.violations)


def test_a_missing_anchor_file_cannot_be_checked(ran: History, tmp_path: Path) -> None:
    with pytest.raises(AuditCheckInputError, match="anchor file"):
        check_log(ran.path, KEY.encode(), BUNDLE, EVIDENCE, tmp_path / "none")


@pytest.mark.parametrize("keep", [1, 3, None])
def test_it_agrees_with_the_gateways_anchor_check(ran: History, keep: int | None) -> None:
    if keep is not None:
        _truncate(ran, keep)
    report = check_log(ran.path, KEY.encode(), BUNDLE, EVIDENCE, _anchor(ran))
    scan = gateway_anchor.read_anchors(_anchor(ran), KEY.encode(), required=True)
    heads = [str(line["hash"]) for line in scan_log(ran.path, KEY).lines]
    theirs = gateway_anchor.behind(scan.anchors, heads)
    assert len(theirs) == len(report.violations)


def test_cli_check_with_an_anchor(
    ran: History, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    args = ["audit", "check", str(ran.path), "--bundle", str(BUNDLE), "--anchor", str(_anchor(ran))]
    assert main(args) == 0
    _truncate(ran, 2)
    assert main(args) == 1
    assert "tail was removed" in capsys.readouterr().out
    assert main([*args[:-1], str(ran.path) + ".nope"]) == 2


def test_a_cut_log_is_one_violation_however_many_anchors(ran: History) -> None:
    for _ in range(5):
        ran.call("get_health", PROD)
    ran.log.checkpoint()
    _truncate(ran, 2)
    report = check_log(ran.path, KEY.encode(), BUNDLE, EVIDENCE, _anchor(ran))
    (only,) = report.violations
    assert only.detail.startswith("the log has 2 lines; the anchor at line ")
    assert "covers more — the log was truncated or replaced" in only.detail


@pytest.mark.parametrize(
    "dump",
    [
        pytest.param(lambda r: json.dumps(r, separators=(",", ":")), id="keys-reordered"),
        pytest.param(lambda r: json.dumps(r, sort_keys=True), id="space-padded"),
    ],
)
def test_a_non_canonical_anchor_line_is_a_log_violation(ran: History, dump: object) -> None:
    first, *rest = _anchor(ran).read_bytes().splitlines(keepends=True)
    record = json.loads(first)
    text = dump(dict(sorted(record.items(), reverse=True)))  # type: ignore[operator]
    _anchor(ran).write_bytes(text.encode() + b"\n" + b"".join(rest))
    report = check_log(ran.path, KEY.encode(), BUNDLE, EVIDENCE, _anchor(ran))
    assert [v.detail for v in report.violations] == ["anchor line 1: not a canonical JSON object"]


def test_cli_check_uses_the_anchor_file_beside_the_log(
    ran: History, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    args = ["audit", "check", str(ran.path), "--bundle", str(BUNDLE)]
    _truncate(ran, 2)
    assert main(args) == 1
    out = capsys.readouterr().out
    assert "tail was removed" in out and f"anchors: {_anchor(ran)}" in out
    assert main([*args, "--no-anchor"]) == 0


def test_cli_check_refuses_a_cut_log_whose_anchor_file_was_deleted(
    ran: History, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Council round 7: with the anchor file deleted too, check said OK and printed a note."""
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    args = ["audit", "check", str(ran.path), "--bundle", str(BUNDLE)]
    _truncate(ran, 2)
    _anchor(ran).unlink()
    assert main(args) == 1
    assert "FAILED: no anchor file for this non-empty log" in capsys.readouterr().out
    assert main([*args, "--no-anchor"]) == 0
