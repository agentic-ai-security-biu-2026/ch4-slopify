"""Audit log: line builders, chain sealing, durable writer, offline verifier, CLI (CONTRACTS 11)."""

import json
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from clausewall.canonical import canonical_json, sha256_json
from clausewall.cli import main
from clausewall.gateway import audit
from clausewall.gateway.audit import (
    GENESIS,
    AuditError,
    AuditLog,
    Stamp,
    approval_grant_line,
    bundle_line,
    decision_line,
    elevation_grant_line,
    new_receipt_id,
    result_line,
    seal,
    session_line,
)
from clausewall.gateway.engine import Decision

KEY = "demo-receipt-key-not-secret"
BUNDLE = "21a1be0bfcf84dc2276a872fc4a4f808094253381c36546c90b3029bb0967d6d"
RECEIPT = "r-5f0c2a9e41d7b306"
SESSION = "s-3b8e0f6a2c914d57a1e0b9c4d2f87a16"
START = Stamp("2026-11-27T07:00:00Z", "simulated", BUNDLE)
CALL = Stamp("2026-11-27T07:05:00Z", "simulated", BUNDLE)
ALLOW = Decision("allow", None, ("B-agent-read",), ("baseline",))

# CONTRACTS.md section 11 worked example, verbatim.
EXAMPLE = tuple(
    "".join(parts)
    for parts in (
        (
            '{"args_sha256":null,"bundle_sha256":"21a1be0bfcf84dc2276a872fc4a4f808094253381c36546'
            'c90b3029bb0967d6d","clauses":null,"clock":"simulated","decision":null,"event":"bundl'
            'e","hash":"bc1acdfa12c8699ec17fdf8d6f2f63d6e76c5b781c17dcc93babf33eb7b9ff77","ok":tr'
            'ue,"policy_ids":null,"prev_hash":"00000000000000000000000000000000000000000000000000'
            '00000000000000","principal":null,"reason":null,"receipt_id":null,"resource":null,"se'
            'q":0,"session_id":null,"sig":"6c4b025149f78c9573efecd77c73c8b8c381599753ac1b039c7b1d'
            '6dcbb736df","tool":null,"ts":"2026-11-27T07:00:00Z"}'
        ),
        (
            '{"args_sha256":"0853359deef80d50cf9263888d79d0f41dc8dee5d6d434adaf8f1cbcffe9b534","b'
            'undle_sha256":"21a1be0bfcf84dc2276a872fc4a4f808094253381c36546c90b3029bb0967d6d","cl'
            'auses":["baseline"],"clock":"simulated","decision":"allow","event":"decision","hash"'
            ':"43c242a3af669dab778caf18e30fc64566977658f27c4fed253bfcdcb04e08e8","policy_ids":["B'
            '-agent-read"],"prev_hash":"bc1acdfa12c8699ec17fdf8d6f2f63d6e76c5b781c17dcc93babf33eb'
            '7b9ff77","principal":"Agent::agent","reason":null,"receipt_id":"r-5f0c2a9e41d7b306",'
            '"request_id":"69037fa01c2ea64e","resource":"Environment::prod-checkout","seq":1,"ses'
            'sion_id":"s-3b8e0f6a2c914d57a1e0b9c4d2f87a16","sig":"3fa8ef2689b9267e6288eae69d1d1fe'
            'c3931cdd86b65bc5e35b4a90d1bc001be","tool":"get_health","ts":"2026-11-27T07:05:00Z"}'
        ),
        (
            '{"args_sha256":"0853359deef80d50cf9263888d79d0f41dc8dee5d6d434adaf8f1cbcffe9b534","b'
            'undle_sha256":"21a1be0bfcf84dc2276a872fc4a4f808094253381c36546c90b3029bb0967d6d","cl'
            'auses":null,"clock":"simulated","decision":null,"error":null,"event":"result","hash"'
            ':"32eb3b2183d185c803a85ca38cb155424e69e8dd309910bbd54fe58079ae4a8c","ok":true,"polic'
            'y_ids":null,"prev_hash":"43c242a3af669dab778caf18e30fc64566977658f27c4fed253bfcdcb04'
            'e08e8","principal":"Agent::agent","reason":null,"receipt_id":"r-5f0c2a9e41d7b306","r'
            'esource":"Environment::prod-checkout","result_sha256":"1a655b296e2eb7044f67733c21c1e'
            '0745a1d7fa3d76a21ed0e49bc3af8ef7766","seq":2,"session_id":"s-3b8e0f6a2c914d57a1e0b9c'
            '4d2f87a16","sig":"623a90eaecd3ba4809eeb5efdb647cd7f4ff049f61aee314b3614f30ca1ea562",'
            '"tool":"get_health","ts":"2026-11-27T07:05:00Z"}'
        ),
    )
)

COMMON = {
    "seq", "ts", "clock", "event", "receipt_id", "session_id", "principal", "tool",
    "args_sha256", "resource", "decision", "policy_ids", "clauses", "reason", "bundle_sha256",
    "prev_hash", "hash", "sig",
}  # fmt: skip
UNSEALED = COMMON - {"seq", "prev_hash", "hash", "sig"}


def _decided(decision: Decision = ALLOW, tool: str = "get_health") -> dict[str, object]:
    return decision_line(
        CALL,
        receipt_id=RECEIPT,
        principal="Agent::agent",
        session_id=SESSION,
        tool=tool,
        args_sha256=sha256_json({"env": "prod-checkout"}),
        resource="Environment::prod-checkout",
        decision=decision,
        request_id="69037fa01c2ea64e",
    )


def _example_events() -> tuple[dict[str, object], ...]:
    decided = _decided()
    body = {"ok": True, "result": {"env": "prod-checkout", "status": "degraded"}}
    result = result_line(
        CALL, decided=decided, ok=True, result_sha256=sha256_json(body), error=None
    )
    return bundle_line(START, ok=True, reason=None), decided, result


def _write_example(path: Path) -> AuditLog:
    log = AuditLog(path, KEY)
    for event in _example_events():
        log.append(event)
    return log


def _example_bytes() -> bytes:
    return "".join(line + "\n" for line in EXAMPLE).encode()


# --- worked example and sealing ----------------------------------------------------------------


def test_worked_example_is_reproduced_byte_for_byte(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    _write_example(path)
    assert path.read_bytes() == _example_bytes()


def test_seal_is_pure_and_matches_the_example() -> None:
    first = seal({**bundle_line(START, ok=True, reason=None), "seq": 0}, GENESIS, KEY)
    assert canonical_json(first).decode() == EXAMPLE[0]
    assert seal({**first, "hash": "x", "sig": "y"}, GENESIS, KEY) == first


def test_example_verifies_offline(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_bytes(_example_bytes())
    assert audit.scan_log(path, KEY).problems == ()


def test_chain_continues_across_reopen(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    _write_example(path)
    line = AuditLog(path, KEY).append(bundle_line(START, ok=True, reason=None))
    assert line["seq"] == 3
    assert line["prev_hash"] == json.loads(EXAMPLE[2])["hash"]
    assert audit.scan_log(path, KEY).problems == ()


def test_missing_directory_and_empty_file_start_a_new_chain(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "dir" / "audit.jsonl"
    first = AuditLog(path, KEY).append(bundle_line(START, ok=True, reason=None))
    assert (first["seq"], first["prev_hash"]) == (0, GENESIS)
    empty = tmp_path / "empty.jsonl"
    empty.write_bytes(b"")
    assert AuditLog(empty, KEY).append(bundle_line(START, ok=False, reason="x"))["seq"] == 0


def test_empty_key_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_bytes(_example_bytes())
    with pytest.raises(AuditError, match="empty audit key"):
        AuditLog(path, "")
    with pytest.raises(AuditError, match="empty audit key"):
        audit.scan_log(path, "")
    with pytest.raises(AuditError, match="empty audit key"):
        seal({"seq": 0}, GENESIS, "")


def test_receipt_id_format() -> None:
    ids = {new_receipt_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(re.fullmatch(r"r-[0-9a-f]{16}", receipt) for receipt in ids)


# --- builders emit exactly the documented keys -------------------------------------------------


def test_builders_emit_exactly_the_contract_keys() -> None:
    decided = _decided(Decision("allow", None), tool="approve")
    lines = {
        "bundle": bundle_line(START, ok=True, reason=None),
        "decision": _decided(),
        "result": result_line(CALL, decided=_decided(), ok=False, result_sha256=None, error="e"),
        "approval": approval_grant_line(
            CALL, decided=decided, request_id="q", approver="alice", issued_at=CALL.ts,
            tool="delete_environment", resource="Environment::prod-checkout", args_sha256="a" * 64,
        ),
        "elevation": elevation_grant_line(
            CALL, decided=decided, agent="agent", session_id=SESSION, granted_at=CALL.ts
        ),
        "session": session_line(
            CALL, receipt_id=RECEIPT, principal="Agent::agent", session_id=SESSION,
            ended_session_id=None,
        ),
    }  # fmt: skip
    extras = {
        "bundle": {"ok"},
        "decision": {"request_id"},
        "result": {"ok", "result_sha256", "error"},
        "approval": {"grant"},
        "elevation": {"grant"},
        "session": {"ended_session_id"},
    }
    for name, line in lines.items():
        assert set(line) == UNSEALED | extras[name], name
        sealed = seal({**line, "seq": 0}, GENESIS, KEY)
        assert set(sealed) == COMMON | extras[name], name
    assert set(lines["approval"]["grant"]) == {
        "type",
        "request_id",
        "approver",
        "issued_at",
        "tool",
        "resource",
        "args_sha256",
    }
    assert set(lines["elevation"]["grant"]) == {"type", "agent", "session_id", "granted_at"}


def test_builders_fill_documented_values() -> None:
    denied = _decided(Decision("deny", "no_session"))
    assert (denied["policy_ids"], denied["clauses"], denied["reason"]) == ([], [], "no_session")
    result = result_line(CALL, decided=_decided(), ok=True, result_sha256="h", error=None)
    assert (result["decision"], result["policy_ids"], result["receipt_id"]) == (None, None, RECEIPT)
    grant = approval_grant_line(
        CALL,
        decided=_decided(tool="approve"),
        request_id="q",
        approver="bob",
        issued_at=CALL.ts,
        tool="delete_environment",
        resource="Environment::prod-checkout",
        args_sha256="a" * 64,
    )
    assert (grant["tool"], grant["session_id"], grant["resource"]) == ("approve", None, None)
    # the approved request is named inside the grant, the line's own tool stays "approve"
    assert (grant["grant"]["tool"], grant["grant"]["resource"]) == (  # type: ignore[index]
        "delete_environment",
        "Environment::prod-checkout",
    )


def test_result_and_grant_must_follow_an_allow_decision() -> None:
    with pytest.raises(AuditError, match="allow decision"):
        result_line(CALL, decided=_decided(Decision("deny", "x")), ok=True, result_sha256=None,
                    error=None)  # fmt: skip
    with pytest.raises(AuditError, match="allow decision"):
        elevation_grant_line(
            CALL, decided=bundle_line(START, ok=True, reason=None), agent="agent",
            session_id=SESSION, granted_at=CALL.ts,
        )  # fmt: skip


def test_append_refuses_malformed_or_float_events(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl", KEY)
    with pytest.raises(AuditError, match="malformed"):
        log.append({**_decided(), "extra": 1})
    with pytest.raises(AuditError, match="canonical"):
        log.append({**_decided(), "request_id": 1.5})
    assert log.append(_decided())["seq"] == 0
    assert audit.scan_log(tmp_path / "audit.jsonl", KEY).problems == ()


# --- tampering -----------------------------------------------------------------------------------


def _reencode(line: str, **changes: object) -> str:
    return canonical_json({**json.loads(line), **changes}).decode()


def _rehashed(line: str) -> str:
    body = {**json.loads(line), "decision": "deny"}
    return _reencode(line, decision="deny", hash=sha256_json(audit._unsigned(body)))


def _forged(line: str) -> str:
    body = {**json.loads(line), "decision": "deny"}
    return canonical_json(seal(body, str(body["prev_hash"]), "attacker-key")).decode()


Tamper = Callable[[list[str]], list[str]]
TAMPERS: dict[str, Tamper] = {
    "edited field": lambda ls: [ls[0], _reencode(ls[1], decision="deny"), ls[2]],
    "edited and rehashed": lambda ls: [ls[0], _rehashed(ls[1]), ls[2]],
    "forged with another key": lambda ls: [ls[0], _forged(ls[1]), ls[2]],
    "deleted line": lambda ls: [ls[0], ls[2]],
    "inserted replayed line": lambda ls: [ls[0], ls[1], ls[1], ls[2]],
    "reordered lines": lambda ls: [ls[0], ls[2], ls[1]],
    "non-canonical encoding": lambda ls: [ls[0], json.dumps(json.loads(ls[1])), ls[2]],
    "trailing garbage": lambda ls: [*ls, "garbage"],
    "blank line": lambda ls: [ls[0], "", ls[1], ls[2]],
}


@pytest.mark.parametrize("name", sorted(TAMPERS))
def test_tampering_is_detected_offline_and_on_open(tmp_path: Path, name: str) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_text("".join(line + "\n" for line in TAMPERS[name](list(EXAMPLE))))
    assert audit.scan_log(path, KEY).problems
    with pytest.raises(AuditError, match="does not verify"):
        AuditLog(path, KEY)


def test_problems_name_the_line(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_text("".join(line + "\n" for line in TAMPERS["edited field"](list(EXAMPLE))))
    assert [str(problem) for problem in audit.scan_log(path, KEY).problems] == [
        "line 2: hash does not match the line content (edited)"
    ]


def test_wrong_key_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_bytes(_example_bytes())
    assert len(audit.scan_log(path, "other-key").problems) == 3
    with pytest.raises(AuditError, match="bad signature"):
        AuditLog(path, "other-key")


def test_partial_last_line_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_bytes(_example_bytes()[:-40])
    problems = audit.scan_log(path, KEY).problems
    assert [p.line for p in problems] == [3]
    assert "partial last line" in problems[0].message


def test_dropping_the_tail_verifies_but_moves_the_head(tmp_path: Path) -> None:
    """Documented limit: tail truncation needs an external anchor of the latest hash."""
    path = tmp_path / "audit.jsonl"
    path.write_text("".join(line + "\n" for line in EXAMPLE[:2]))
    assert audit.scan_log(path, KEY).problems == ()
    anchored = json.loads(EXAMPLE[2])["hash"]
    assert audit.scan_log(path, KEY).head != anchored


# --- concurrency and write failures --------------------------------------------------------------


def test_concurrent_appends_form_one_valid_chain(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, KEY)
    seqs: list[object] = []

    def worker() -> None:
        for _ in range(20):
            seqs.append(log.append(_decided())["seq"])

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(seqs) == list(range(160))  # type: ignore[type-var]
    assert audit.scan_log(path, KEY).problems == ()


def _failing_fsync(fd: int) -> None:
    raise OSError(5, "simulated disk error")


def test_failed_write_is_rolled_back_and_the_chain_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "audit.jsonl"
    log = _write_example(path)
    with monkeypatch.context() as patch:
        patch.setattr(audit.os, "fsync", _failing_fsync)
        with pytest.raises(AuditError, match="simulated disk error"):
            log.append(_decided())
    assert path.read_bytes() == _example_bytes()
    assert log.append(_decided())["seq"] == 3
    assert audit.scan_log(path, KEY).problems == ()


def _failing_truncate(path: object, size: int) -> None:
    raise OSError(30, "read-only file system")


def test_failed_rollback_disables_the_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = _write_example(tmp_path / "audit.jsonl")
    with monkeypatch.context() as patch:
        patch.setattr(audit.os, "fsync", _failing_fsync)
        patch.setattr(audit.os, "truncate", _failing_truncate)
        with pytest.raises(AuditError, match="log disabled"):
            log.append(_decided())
    with pytest.raises(AuditError, match="disabled after a failed write"):
        log.append(_decided())


def test_outside_modification_blocks_appends(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = _write_example(path)
    with path.open("ab") as handle:
        handle.write(b"x\n")
    with pytest.raises(AuditError, match="modified outside"):
        log.append(_decided())
    assert path.read_bytes() == _example_bytes() + b"x\n"


# --- CLI -----------------------------------------------------------------------------------------

SHOW = """\
 seq time     event    who    tool                 target        outcome
-- 2026-11-27
   0 07:00:00 bundle   -      -                    -             loaded 21a1be0bfcf8
   1 07:05:00 decision agent  get_health           prod-checkout ALLOW baseline
   2 07:05:00 result   agent  get_health           prod-checkout ok
"""


@pytest.fixture
def example_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    path = tmp_path / "audit.jsonl"
    path.write_bytes(_example_bytes())
    return path


def test_cli_verify_ok(example_log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["audit", "verify", str(example_log)]) == 1  # no anchor file beside it
    capsys.readouterr()
    assert main(["audit", "verify", str(example_log), "--no-anchor"]) == 0
    head = json.loads(EXAMPLE[2])["hash"]
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"OK: 3 lines, head {head}"
    assert out[1] == "anchors: not checked (--no-anchor); a cut log cannot be detected (R7)"


def test_cli_verify_reports_problems(example_log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    example_log.write_text("".join(line + "\n" for line in (EXAMPLE[0], EXAMPLE[2])))
    assert main(["audit", "verify", str(example_log)]) == 1
    out = capsys.readouterr().out
    assert "line 2: seq is 2, expected 1" in out
    assert out.endswith("FAILED: 2 problems in " + str(example_log) + "\n")


def test_cli_requires_the_key(
    example_log: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("CLAUSEWALL_RECEIPT_KEY")
    assert main(["audit", "verify", str(example_log)]) == 1
    assert "CLAUSEWALL_RECEIPT_KEY is not set" in capsys.readouterr().err


def test_cli_verify_missing_file(tmp_path: Path, example_log: Path) -> None:
    assert main(["audit", "verify", str(tmp_path / "missing.jsonl")]) == 1


def test_cli_show(example_log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["audit", "show", str(example_log)]) == 0
    out = capsys.readouterr().out
    assert out == SHOW
    assert max(len(row) for row in out.splitlines()) < 100


def test_cli_show_one_receipt(example_log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["audit", "show", str(example_log), "--receipt", RECEIPT]) == 0
    assert capsys.readouterr().out.count("get_health") == 2
    assert main(["audit", "show", str(example_log), "--receipt", "r-0000000000000000"]) == 1


def test_cli_show_renders_every_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, KEY)
    approve = log.append(
        decision_line(
            CALL, receipt_id="r-1", principal="Engineer::alice", session_id=None,
            tool="approve", args_sha256=None, resource="Platform::slopify",
            decision=Decision("allow", None, ("p",), ("P1",)), request_id=None,
        )
    )  # fmt: skip
    events = (
        bundle_line(START, ok=False, reason="bundle_invalid"),
        approval_grant_line(
            CALL, decided=approve, request_id="69037fa01c2ea64e", approver="alice",
            issued_at=CALL.ts, tool="delete_environment", resource="Environment::prod-checkout",
            args_sha256="a" * 64,
        ),
        elevation_grant_line(
            CALL, decided=approve, agent="agent", session_id=SESSION, granted_at=CALL.ts
        ),
        session_line(
            Stamp("2026-11-28T00:00:00Z", "real", BUNDLE), receipt_id="r-2",
            principal="Agent::agent", session_id=SESSION, ended_session_id=SESSION,
        ),
        _decided(Decision("require_approval", "approval_required", ("x",), ("P1", "P3a"))),
        result_line(CALL, decided=_decided(), ok=False, result_sha256=None, error="timeout"),
    )  # fmt: skip
    for event in events:
        log.append(event)
    assert main(["audit", "show", str(path)]) == 0
    out = capsys.readouterr().out
    for expected in (
        "ALLOW P1",
        "FAILED bundle_invalid 21a1be0bfcf8",
        "69037fa01c2ea64e by alice",
        "agent in s-3b8e0f6a",
        "-- 2026-11-28",
        "new s-3b8e0f6a ends s-3b8e0f6a",
        "HOLD approval_required P1,P3a",
        "error timeout",
    ):
        assert expected in out
    assert max(len(row) for row in out.splitlines()) < 100


def test_cli_show_refuses_a_broken_chain(
    example_log: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    example_log.write_bytes(_example_bytes() + b"garbage\n")
    assert main(["audit", "show", str(example_log)]) == 1
    assert "line 4: not valid JSON" in capsys.readouterr().out


def test_fsync_is_called_per_append(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    real_fsync = os.fsync

    def counting_fsync(fd: int) -> None:
        calls.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(audit.os, "fsync", counting_fsync)
    log = AuditLog(tmp_path / "audit.jsonl", KEY, anchoring=None)
    for event in _example_events():
        log.append(event)
    assert len(calls) == 3
    calls.clear()
    _write_example(tmp_path / "anchored" / "audit.jsonl")
    assert len(calls) == 5  # plus the genesis anchor at open and one right after the allow line
