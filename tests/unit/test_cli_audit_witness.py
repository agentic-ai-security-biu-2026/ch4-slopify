"""`clausewall audit verify|check --witness`: a live witness, an exported file, or neither."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from clausewall.cli import main
from clausewall.gateway.audit import AuditLog, Stamp, bundle_line
from clausewall.signed_link import encode_key, new_nonce
from clausewall.signing import public_bytes
from clausewall.witness.client import WitnessClient, request

from ..witness_lab import GATEWAY_KEY, WITNESS_PUBLIC, RunningWitness, running_witness

KEY = "cli-witness-key-not-secret"
LINE = bundle_line(Stamp("2026-11-27T07:00:00Z", "real", "b" * 64), ok=True, reason=None)


@pytest.fixture
def witness(tmp_path: Path) -> Iterator[RunningWitness]:
    with running_witness(tmp_path / "witness" / "store.jsonl") as running:
        yield running


@pytest.fixture
def log(tmp_path: Path, witness: RunningWitness, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    monkeypatch.setenv("CLAUSEWALL_WITNESS_PUBKEY", encode_key(WITNESS_PUBLIC))
    path = tmp_path / "audit.jsonl"
    writer = AuditLog(path, KEY, witness=WitnessClient(witness.settings))
    for _ in range(4):
        writer.append(LINE)
    writer.checkpoint()
    writer.append(LINE)
    return path


def _cut(log: Path, keep: int) -> None:
    log.write_bytes(b"".join(log.read_bytes().splitlines(keepends=True)[:keep]))


def test_verify_says_how_far_the_witness_signed(
    log: Path, witness: RunningWitness, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["audit", "verify", str(log), "--witness", witness.url]) == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith(f"witness: {witness.url} signed line 4 of 5, as of ")
    assert "the 1 line(s) after it are not witnessed yet" in last and "[LAB KEY" in last


def test_the_gateways_own_log_is_compared_by_default(
    log: Path, witness: RunningWitness, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("CLAUSEWALL_WITNESS_URL", witness.url)
    assert main(["audit", "verify", str(log)]) == 0
    assert "!!! NO WITNESS" in capsys.readouterr().out  # not known to be the gateway's own log
    monkeypatch.setenv("CLAUSEWALL_AUDIT_PATH", str(log))
    log.write_bytes(b"")
    log.with_name(log.name + ".anchors").unlink()
    assert main(["audit", "verify", str(log)]) == 1
    assert "the log has 0 lines; the witness signed 4" in capsys.readouterr().out


def test_an_exported_file_works_without_the_witness(
    log: Path, witness: RunningWitness, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    url = f"{witness.url}/export?log_id=clausewall&nonce={new_nonce()}"
    status, raw = request("GET", url, None, 2)
    assert status == 200
    export = tmp_path / "export.jsonl"
    export.write_bytes(raw)
    witness.stop()
    command = ["audit", "verify", str(log), "--no-anchor", "--witness"]
    assert main([*command, str(export)]) == 0
    _cut(log, 2)
    assert main([*command, str(export)]) == 1
    assert "the witness signed 4" in capsys.readouterr().out
    assert main([*command, str(tmp_path / "none")]) == 1
    assert main([*command, witness.url]) == 1  # asked for and not there: not a pass


def test_the_key_must_be_the_pinned_one(
    log: Path, witness: RunningWitness, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    command = ["audit", "verify", str(log), "--witness", witness.url]
    assert main([*command, "--witness-key", encode_key(public_bytes(GATEWAY_KEY))]) == 1
    assert "wrong witness key" in capsys.readouterr().out
    assert main([*command, "--witness-key", "short"]) == 1
    monkeypatch.delenv("CLAUSEWALL_WITNESS_PUBKEY")
    assert main(command) == 1
    assert "no pinned witness key" in capsys.readouterr().out
    assert main(["audit", "check", str(log), "--witness", witness.url]) == 2
