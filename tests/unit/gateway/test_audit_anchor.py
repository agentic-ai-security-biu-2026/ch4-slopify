"""The writer's anchor checkpoints (clausewall/gateway/anchor.py, residual R7)."""

import json
from pathlib import Path

import pytest

from clausewall.canonical import sha256_json
from clausewall.gateway import anchor as anchors
from clausewall.gateway import audit
from clausewall.gateway.audit import (
    Anchoring,
    AuditError,
    AuditLog,
    Stamp,
    bundle_line,
    decision_line,
    new_receipt_id,
)
from clausewall.gateway.engine import Decision

KEY = "anchor-test-key-not-secret"
STAMP = Stamp("2026-11-27T07:00:00Z", "real", "b" * 64)
ALLOW = Decision("allow", None, ("baseline",), ())
DENY = Decision("deny", "policy_forbid", ("p",), ("P1",))


def _decision(decision: Decision = ALLOW) -> dict[str, object]:
    return decision_line(
        STAMP, receipt_id=new_receipt_id(), principal="Agent::agent", session_id="s-1",
        tool="get_health", args_sha256=sha256_json({}), resource="Environment::prod-checkout",
        decision=decision, request_id="0" * 32,
    )  # fmt: skip


def _anchors(path: Path) -> tuple[anchors.Anchor, ...]:
    scan = anchors.read_anchors(anchors.default_anchor_path(path), KEY.encode(), required=True)
    assert scan.problems == ()
    return scan.anchors


def _lines(path: Path) -> list[bytes]:
    return path.read_bytes().splitlines(keepends=True)


@pytest.fixture
def log_path(tmp_path: Path) -> Path:
    path = tmp_path / "audit" / "audit.jsonl"
    log = AuditLog(path, KEY)
    log.append(bundle_line(STAMP, ok=True, reason=None))
    log.append(_decision(DENY))
    log.append(_decision())  # an allow: anchored before append returns
    log.append(_decision(DENY))
    return path


def test_an_allow_is_anchored_before_append_returns(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, KEY)
    log.append(bundle_line(STAMP, ok=True, reason=None))
    log.append(_decision(DENY))
    assert not anchors.default_anchor_path(path).exists()  # nothing due yet
    line = log.append(_decision())
    (only,) = _anchors(path)
    assert (only.line_count, only.head, only.bundle_sha256) == (3, line["hash"], "b" * 64)
    assert log.latest_anchor() == only


def test_every_n_lines_and_checkpoint(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, KEY, Anchoring(every=3))
    for _ in range(7):
        log.append(_decision(DENY))
    assert [a.line_count for a in _anchors(path)] == [3, 6]
    final = log.checkpoint()
    assert final is not None and final.line_count == 7
    assert log.checkpoint() == final  # nothing new: no second record
    assert [a.line_count for a in _anchors(path)] == [3, 6, 7]


def test_reopening_anchors_what_no_anchor_covers(log_path: Path) -> None:
    assert [a.line_count for a in _anchors(log_path)] == [3]
    reopened = AuditLog(log_path, KEY)
    assert [a.line_count for a in _anchors(log_path)] == [3, 4]
    assert reopened.latest_anchor() == _anchors(log_path)[-1]


@pytest.mark.parametrize("keep", [0, 1, 2])
def test_a_truncated_log_is_refused(log_path: Path, keep: int) -> None:
    log_path.write_bytes(b"".join(_lines(log_path)[:keep]))
    assert audit.scan_log(log_path, KEY).problems == ()  # the chain alone cannot tell
    with pytest.raises(AuditError, match=r"behind its anchors.*tail was removed"):
        AuditLog(log_path, KEY)


def test_a_deleted_log_is_refused(log_path: Path) -> None:
    log_path.unlink()
    with pytest.raises(AuditError, match="has 0 lines but was anchored at 3"):
        AuditLog(log_path, KEY)


def test_another_log_of_the_same_length_is_refused(log_path: Path, tmp_path: Path) -> None:
    other = tmp_path / "other.jsonl"
    log = AuditLog(other, KEY, anchoring=None)
    for event in (bundle_line(STAMP, ok=True, reason=None), _decision(), _decision()):
        log.append(event)
    log_path.write_bytes(other.read_bytes())
    with pytest.raises(AuditError, match="line 3 is not the line anchored"):
        AuditLog(log_path, KEY)


def _rewrite_anchor(path: Path, **changes: object) -> None:
    anchor_path = anchors.default_anchor_path(path)
    record = json.loads(anchor_path.read_bytes().splitlines()[0])
    record.update(changes)
    anchor_path.write_text(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"line_count": 1}, "bad signature"),
        ({"sig": "0" * 64}, "bad signature"),
        ({"v": 2}, "not an anchor record"),
        ({"line_count": "3"}, "wrong type"),
    ],
)
def test_an_edited_anchor_is_refused(
    log_path: Path, changes: dict[str, object], message: str
) -> None:
    _rewrite_anchor(log_path, **changes)
    with pytest.raises(AuditError, match=message):
        AuditLog(log_path, KEY)


def test_a_partial_or_garbage_anchor_file_is_refused(log_path: Path) -> None:
    anchor_path = anchors.default_anchor_path(log_path)
    anchor_path.write_bytes(anchor_path.read_bytes()[:-10])
    with pytest.raises(AuditError, match="partial last line"):
        AuditLog(log_path, KEY)
    anchor_path.write_bytes(b"garbage\n")
    with pytest.raises(AuditError, match="not valid JSON"):
        AuditLog(log_path, KEY)


def test_another_key_cannot_sign_anchors(log_path: Path) -> None:
    with pytest.raises(AuditError):
        AuditLog(log_path, "another-key")


def test_an_anchor_signature_is_not_a_log_line_signature(log_path: Path) -> None:
    record = json.loads(anchors.default_anchor_path(log_path).read_bytes().splitlines()[0])
    body = {k: v for k, v in record.items() if k != "sig"}
    assert record["sig"] != audit._sign(sha256_json(body), KEY.encode())


def test_a_missing_anchor_file_is_trusted_on_first_use(log_path: Path) -> None:
    """Documented: a log written before anchors existed, or whose anchor file was deleted, opens
    and is anchored from here on. Only a copy of the anchors kept elsewhere catches that."""
    anchors.default_anchor_path(log_path).unlink()
    log_path.write_bytes(b"".join(_lines(log_path)[:2]))
    AuditLog(log_path, KEY)
    assert [a.line_count for a in _anchors(log_path)] == [2]


def test_the_anchor_file_can_live_elsewhere(tmp_path: Path) -> None:
    witness = tmp_path / "witness" / "anchors.jsonl"
    path = tmp_path / "audit.jsonl"
    AuditLog(path, KEY, Anchoring(path=witness)).append(_decision())
    assert not anchors.default_anchor_path(path).exists()
    assert len(anchors.read_anchors(witness, KEY.encode(), required=True).anchors) == 1
    path.write_bytes(b"")
    with pytest.raises(AuditError, match="behind its anchors"):
        AuditLog(path, KEY, Anchoring(path=witness))
    AuditLog(path, KEY, anchoring=None)  # without anchors nothing is checked


def test_anchoring_off_writes_no_file(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, KEY, anchoring=None)
    log.append(_decision())
    assert log.checkpoint() is None and log.anchor_path is None
    assert not anchors.default_anchor_path(path).exists()


def test_a_failed_anchor_write_disables_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, KEY)

    def failing(*args: object) -> None:
        raise OSError(28, "no space left on device")

    monkeypatch.setattr(anchors, "append_anchor", failing)
    with pytest.raises(AuditError, match=r"anchor write failed.*log disabled"):
        log.append(_decision())
    assert len(audit.scan_log(path, KEY).lines) == 1  # the allow line stands; nothing runs
    with pytest.raises(AuditError, match="disabled"):
        log.append(_decision(DENY))


def test_a_failed_anchor_fsync_leaves_no_partial_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, KEY)
    log.append(_decision())
    real_fsync = anchors.os.fsync
    calls = {"n": 0}

    def fail_second(fd: int) -> None:  # the line's fsync passes, the anchor's fails
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError(5, "simulated disk error")
        real_fsync(fd)

    monkeypatch.setattr(anchors.os, "fsync", fail_second)
    with pytest.raises(AuditError, match="anchor write failed"):
        log.append(_decision())
    monkeypatch.undo()
    assert [a.line_count for a in _anchors(path)] == [1]  # the failed record was truncated
