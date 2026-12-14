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
    assert [a.line_count for a in _anchors(path)] == [0]  # genesis only: nothing due yet
    line = log.append(_decision())
    genesis, only = _anchors(path)
    assert (genesis.line_count, genesis.head, genesis.bundle_sha256) == (0, "0" * 64, None)
    assert (only.line_count, only.head, only.bundle_sha256) == (3, line["hash"], "b" * 64)
    assert log.latest_anchor() == only


def test_an_empty_log_is_anchored_at_open(tmp_path: Path) -> None:
    """So that from the first line on, a non-empty log without anchors is never a fresh one."""
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, KEY)
    assert [a.line_count for a in _anchors(path)] == [0]
    assert log.latest_anchor() is not None
    AuditLog(path, KEY)  # reopening the still-empty log writes no second genesis anchor
    assert [a.line_count for a in _anchors(path)] == [0]


def test_every_n_lines_and_checkpoint(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, KEY, Anchoring(every=3))
    for _ in range(7):
        log.append(_decision(DENY))
    assert [a.line_count for a in _anchors(path)] == [0, 3, 6]
    final = log.checkpoint()
    assert final is not None and final.line_count == 7
    assert log.checkpoint() == final  # nothing new: no second record
    assert [a.line_count for a in _anchors(path)] == [0, 3, 6, 7]


def test_reopening_anchors_what_no_anchor_covers(log_path: Path) -> None:
    assert [a.line_count for a in _anchors(log_path)] == [0, 3]
    reopened = AuditLog(log_path, KEY)
    assert [a.line_count for a in _anchors(log_path)] == [0, 3, 4]
    assert reopened.latest_anchor() == _anchors(log_path)[-1]


@pytest.mark.parametrize("keep", [0, 1, 2])
def test_a_truncated_log_is_refused(log_path: Path, keep: int) -> None:
    log_path.write_bytes(b"".join(_lines(log_path)[:keep]))
    assert audit.scan_log(log_path, KEY).problems == ()  # the chain alone cannot tell
    with pytest.raises(AuditError, match=r"behind its anchors.*tail was removed"):
        AuditLog(log_path, KEY)


def test_a_log_behind_many_anchors_is_one_problem(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, KEY)
    for _ in range(6):
        log.append(_decision())  # every allow is anchored: genesis plus 6 anchors
    heads = [str(line["hash"]) for line in audit.scan_log(path, KEY).lines]
    problems = anchors.behind(_anchors(path), heads[:2])
    assert problems == (
        f"the log has 2 lines; the anchor at line 6 ({_anchors(path)[-1].ts}) covers more — "
        "the log was truncated or replaced: its tail was removed or an older copy was restored",
    )


def test_a_replaced_log_is_one_problem_naming_the_first_anchor(tmp_path: Path) -> None:
    path, other = tmp_path / "audit.jsonl", tmp_path / "other.jsonl"
    log, fake = AuditLog(path, KEY), AuditLog(other, KEY, anchoring=None)
    for _ in range(4):
        log.append(_decision())
        fake.append(_decision())
    heads = [str(line["hash"]) for line in audit.scan_log(other, KEY).lines]
    (problem,) = anchors.behind(_anchors(path), heads)
    assert problem.startswith("line 1 is not the line anchored at ")
    assert "(and 3 later anchor(s))" in problem and problem.endswith("the log was replaced")


def test_a_genesis_anchor_that_does_not_match_names_genesis() -> None:
    forged = anchors.Anchor(0, "f" * 64, "2026-11-27T07:00:00Z", None)
    (problem,) = anchors.behind((forged,), ["a" * 64])
    assert "found 000000000000…" in problem


def test_a_deleted_log_is_refused(log_path: Path) -> None:
    log_path.unlink()
    with pytest.raises(AuditError, match="has 0 lines; the anchor at line 3"):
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


@pytest.mark.parametrize("how", ["deleted", "emptied"])
def test_a_non_empty_log_without_anchors_is_refused(log_path: Path, how: str) -> None:
    """Deleting (or emptying) the anchor file needs no key: a cut log must not restart on it."""
    anchor_path = anchors.default_anchor_path(log_path)
    if how == "deleted":
        anchor_path.unlink()
    else:
        anchor_path.write_bytes(b"")
    log_path.write_bytes(b"".join(_lines(log_path)[:2]))
    with pytest.raises(AuditError, match=r"has 2 lines but no anchors.*clausewall audit adopt"):
        AuditLog(log_path, KEY)
    assert log_path.read_bytes().count(b"\n") == 2  # nothing written


def test_an_unanchored_log_is_adopted_only_when_asked(
    log_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    anchors.default_anchor_path(log_path).unlink()
    log_path.write_bytes(b"".join(_lines(log_path)[:2]))
    with caplog.at_level("WARNING", logger="clausewall.audit"):
        AuditLog(log_path, KEY, Anchoring(adopt_unanchored=True))
    assert [a.line_count for a in _anchors(log_path)] == [2]
    assert "ADOPTED unanchored audit log" in caplog.text
    AuditLog(log_path, KEY)  # anchored from here on: no flag needed any more


def test_the_adopt_environment_variable(log_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    anchors.default_anchor_path(log_path).unlink()
    monkeypatch.setenv(audit.ADOPT_ENV, "yes")  # only "1" adopts
    with pytest.raises(AuditError, match="no anchors"):
        AuditLog(log_path, KEY)
    monkeypatch.setenv(audit.ADOPT_ENV, "1")
    AuditLog(log_path, KEY)
    assert [a.line_count for a in _anchors(log_path)] == [4]


def test_adopting_never_forgives_a_log_behind_its_anchors(
    log_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(audit.ADOPT_ENV, "1")
    log_path.write_bytes(b"".join(_lines(log_path)[:2]))
    with pytest.raises(AuditError, match="behind its anchors"):
        AuditLog(log_path, KEY, Anchoring(adopt_unanchored=True))


@pytest.mark.parametrize(
    "rewrite",
    [
        pytest.param(lambda r: json.dumps(r, separators=(",", ":")), id="keys-reordered"),
        pytest.param(lambda r: json.dumps(r, sort_keys=True), id="space-padded"),
    ],
)
def test_a_non_canonical_anchor_line_is_refused(log_path: Path, rewrite: object) -> None:
    """Same record, same valid signature, another encoding: refused (anchor.py canonical check)."""
    anchor_path = anchors.default_anchor_path(log_path)
    first, *rest = anchor_path.read_bytes().splitlines(keepends=True)
    record = json.loads(first)
    reordered = dict(sorted(record.items(), reverse=True))
    text = rewrite(reordered)  # type: ignore[operator]
    assert text.encode() != first.rstrip(b"\n")
    assert json.loads(text) == record  # signature still valid over the same content
    anchor_path.write_bytes(text.encode() + b"\n" + b"".join(rest))
    scan = anchors.read_anchors(anchor_path, KEY.encode(), required=True)
    assert scan.problems == ("anchor line 1: not a canonical JSON object",)
    with pytest.raises(AuditError, match="not a canonical JSON object"):
        AuditLog(log_path, KEY)


def test_the_anchor_file_can_live_elsewhere(tmp_path: Path) -> None:
    witness = tmp_path / "witness" / "anchors.jsonl"
    path = tmp_path / "audit.jsonl"
    AuditLog(path, KEY, Anchoring(path=witness)).append(_decision())
    assert not anchors.default_anchor_path(path).exists()
    assert len(anchors.read_anchors(witness, KEY.encode(), required=True).anchors) == 2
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
    assert [a.line_count for a in _anchors(path)] == [0, 1]  # the failed record was truncated
