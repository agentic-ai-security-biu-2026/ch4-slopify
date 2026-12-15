"""Residual R12: the view checks the witness's signatures with its public key, and says so."""

import json
import shutil
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from clausewall.auditcheck import witness as checked_by
from clausewall.canonical import canonical_json, sha256_json
from clausewall.liveview import __main__ as entry
from clausewall.liveview import witnessed
from clausewall.liveview.integrity import LogCheck
from clausewall.liveview.witnessed import WitnessSource
from clausewall.signed_link import encode_key
from clausewall.witness.client import WitnessClient
from clausewall.witness.protocol import DEFAULT_LOG_ID, GENESIS

from ...witness_lab import GATEWAY_KEY, WITNESS_PUBLIC, running_witness


@dataclass
class Signed:
    """A log of ``count`` lines, and the store of a real witness that gets them when told to."""

    log: Path
    client: WitnessClient
    source: WitnessSource
    count: int = 0
    head: str = GENESIS
    sent: int = 0

    def write(self, lines: int = 1) -> None:
        with self.log.open("ab") as handle:
            for _ in range(lines):
                body = {"seq": self.count, "prev_hash": self.head, "event": "session"}
                self.head = sha256_json(body)
                self.count += 1
                handle.write(canonical_json({**body, "hash": self.head, "sig": "0" * 64}) + b"\n")

    def sign(self) -> None:
        lines = [json.loads(raw) for raw in self.log.read_bytes().splitlines()]
        self.client.submit(lines[self.sent :])
        self.sent = len(lines)


@pytest.fixture
def signed(tmp_path: Path) -> Iterator[Signed]:
    with running_witness(tmp_path / "witness" / "checkpoints.jsonl") as witness:
        source = WitnessSource(witness.store_path, WITNESS_PUBLIC, DEFAULT_LOG_ID, lab=True)
        made = Signed(tmp_path / "audit.jsonl", WitnessClient(witness.settings), source)
        made.write(3)
        made.sign()
        yield made


def _state(check: LogCheck) -> tuple[object, object]:
    found = check.integrity()["signatures"]
    assert isinstance(found, dict)
    return found["state"], found.get("signed_lines")


def _detail(check: LogCheck) -> str:
    found = check.integrity()["signatures"]
    assert isinstance(found, dict)
    return str(found["detail"])


def test_a_log_signed_to_its_last_line_is_checked_and_keeps_up(signed: Signed) -> None:
    check = LogCheck(signed.log, signed.source)
    assert _state(check) == ("checked", 3)
    signed.write(2)
    assert _state(check) == ("partial", 3)
    signed.sign()
    assert _state(check) == ("checked", 5)
    report = check.integrity()["signatures"]
    assert isinstance(report, dict) and report["lab_key"] is True and report["signed_at"]


def test_without_a_public_key_nothing_is_called_checked(signed: Signed) -> None:
    check = LogCheck(signed.log)
    assert _state(check) == ("not_checked", None) and _detail(check) == witnessed.NO_KEY


def test_a_line_the_witness_never_signed_is_never_green(signed: Signed) -> None:
    """The finding: whoever can append to the log, without any key."""
    check = LogCheck(signed.log, signed.source)
    assert _state(check) == ("checked", 3)
    signed.write()
    assert check.integrity()["hash_chain"] == "consistent"
    assert _state(check) == ("partial", 3)
    with signed.log.open("ab") as handle:
        handle.write(b'{"seq":')  # not even a whole line
    assert _state(LogCheck(signed.log, signed.source)) == ("partial", 3)


@pytest.mark.parametrize("tail", [b'{"half', b"x"])
def test_bytes_after_the_last_signed_line_are_not_green(signed: Signed, tail: bytes) -> None:
    check = LogCheck(signed.log, signed.source)
    assert _state(check) == ("checked", 3)
    with signed.log.open("ab") as handle:
        handle.write(tail)
    assert _state(check) == ("partial", 3)


@pytest.mark.parametrize("kept", [0, 2])
def test_a_log_rolled_back_fails(signed: Signed, kept: int) -> None:
    check = LogCheck(signed.log, signed.source)
    assert _state(check) == ("checked", 3)
    signed.log.write_bytes(b"".join(signed.log.read_bytes().splitlines(keepends=True)[:kept]))
    assert _state(check)[0] == "failed" and "rolled back" in _detail(check)


def test_a_deleted_log_fails(signed: Signed) -> None:
    check = LogCheck(signed.log, signed.source)
    check.integrity()
    signed.log.unlink()
    assert check.integrity()["exists"] is False
    assert _state(check)[0] == "failed"


def test_another_history_with_correct_hashes_fails(signed: Signed, tmp_path: Path) -> None:
    check = LogCheck(signed.log, signed.source)
    assert _state(check) == ("checked", 3)
    signed.log.unlink()
    other = replace(signed, count=0, head="1" * 64)
    other.write(3)
    assert check.integrity()["hash_chain"] == "broken" and _state(check)[0] == "not_checked"
    forged = replace(signed, count=0, head=GENESIS)
    signed.log.write_bytes(b"")
    with signed.log.open("ab") as handle:
        for seq in range(3):
            body = {"seq": seq, "prev_hash": forged.head, "event": "bundle"}
            forged.head = sha256_json(body)
            handle.write(canonical_json({**body, "hash": forged.head, "sig": "0" * 64}) + b"\n")
    assert check.integrity()["hash_chain"] == "consistent"
    assert _state(check)[0] == "failed" and "replaced" in _detail(check)


def test_a_line_edited_after_it_was_checked_is_noticed(signed: Signed) -> None:
    """Same length, so only the content tells; the part already checked is not taken on trust."""
    check = LogCheck(signed.log, signed.source)
    assert _state(check) == ("checked", 3)
    signed.log.write_bytes(signed.log.read_bytes().replace(b"session", b"decided", 1))
    assert check.integrity()["problem_line"] == 1
    assert _state(check)[0] == "not_checked"


@pytest.mark.parametrize("damage", ["wrong key", "wrong log", "edited", "missing", "empty"])
def test_statements_that_prove_nothing_are_not_green(signed: Signed, damage: str) -> None:
    source, path = signed.source, signed.source.path
    expected = "failed"
    if damage == "wrong key":
        source = replace(source, public_key=GATEWAY_KEY.public_key().public_bytes_raw())
    elif damage == "wrong log":
        source = replace(source, log_id="another")
    elif damage == "edited":
        path.write_bytes(path.read_bytes().replace(b'"line_count":3', b'"line_count":2'))
    else:
        expected = "not_checked"
        path.write_bytes(b"") if damage == "empty" else path.unlink()
    assert _state(LogCheck(signed.log, source)) == (expected, None)


def test_a_statement_that_goes_bad_later_turns_a_green_page_red(signed: Signed) -> None:
    check = LogCheck(signed.log, signed.source)
    assert _state(check) == ("checked", 3)
    with signed.source.path.open("ab") as handle:
        handle.write(signed.source.path.read_bytes().replace(b'"line_count":3', b'"line_count":4'))
    for _ in range(2):  # and stays red
        assert _state(check)[0] == "failed"
        signed.write()


def test_only_new_lines_and_statements_are_verified(
    signed: Signed, monkeypatch: pytest.MonkeyPatch
) -> None:
    verified: list[int] = []
    real = checked_by.check_witness

    def counting(evidence: checked_by.WitnessEvidence, heads: tuple[str, ...]) -> object:
        verified.append(evidence.data.count(b"\n"))
        return real(evidence, heads)

    monkeypatch.setattr(witnessed, "check_witness", counting)
    for _ in range(4):
        signed.write()
        signed.sign()
    check = LogCheck(signed.log, signed.source)
    for _ in range(3):
        assert _state(check) == ("checked", 7)
    signed.write()
    signed.sign()
    assert _state(check) == ("checked", 8)
    assert verified == [5, 1]


def test_a_file_that_cannot_be_read_is_tried_again(signed: Signed, tmp_path: Path) -> None:
    folder = tmp_path / "unreadable"
    folder.mkdir()  # a directory has a size and a time, and cannot be read
    check = LogCheck(signed.log, replace(signed.source, path=folder))
    assert _state(check)[0] == "not_checked" and "cannot read" in _detail(check)
    assert check.integrity()["hash_chain"] == "consistent"
    folder.rmdir()
    shutil.copy(signed.source.path, folder)
    assert _state(check) == ("checked", 3)


@pytest.mark.parametrize(
    ("flags", "why"),
    [
        (["--witness", "w.jsonl"], "go together"),
        (["--witness-key", encode_key(WITNESS_PUBLIC)], "go together"),
        (["--witness", "w.jsonl", "--witness-key", "c2hvcnQ="], "not a 32-byte"),
    ],
)
def test_half_a_configuration_does_not_start(
    flags: list[str], why: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert entry.main(["--audit", "a", "--slopify", "http://127.0.0.1:9", *flags]) == 2
    assert why in capsys.readouterr().err
