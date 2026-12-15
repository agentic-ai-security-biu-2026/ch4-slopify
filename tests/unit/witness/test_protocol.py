"""What the witness signs and refuses, without HTTP (clausewall/witness/protocol.py, store.py)."""

import json
import threading
from pathlib import Path

import pytest

from clausewall.auditcheck.witness import WitnessEvidence, check_witness
from clausewall.canonical import sha256_json
from clausewall.signing import load_private_key, public_bytes, sign
from clausewall.witness import protocol
from clausewall.witness.protocol import (
    GENESIS,
    NOTHING,
    Checkpoint,
    RefusedError,
    WitnessError,
    checkpoint_payload,
    extend,
    read_records,
    rolled_back,
)
from clausewall.witness.store import StoreError, WitnessStore

from ...witness_lab import GATEWAY_KEY, GATEWAY_PEM, WITNESS_KEY, WITNESS_PEM, WITNESS_PUBLIC

NONCE = "n" * 32
Line = dict[str, object]


def chain(count: int, word: str = "a", after: tuple[Line, ...] = ()) -> tuple[Line, ...]:
    lines = list(after)
    for _ in range(count):
        body: Line = {
            "seq": len(lines),
            "prev_hash": lines[-1]["hash"] if lines else GENESIS,
            "word": word,
        }
        lines.append({**body, "hash": sha256_json(body), "sig": "not sent"})
    return tuple(lines)


def at(lines: tuple[Line, ...]) -> Checkpoint:
    return Checkpoint(len(lines), str(lines[-1]["hash"])) if lines else NOTHING


def payload(lines: tuple[Line, ...]) -> Line:
    return checkpoint_payload("clausewall", NONCE, lines)


def refusal(held: Checkpoint, sent: Line) -> str:
    with pytest.raises(RefusedError) as refused:
        extend(held, sent)
    return refused.value.code


def test_new_lines_extend_the_held_head() -> None:
    log = chain(5)
    assert extend(NOTHING, payload(log[:2])) == at(log[:2])
    assert extend(at(log[:2]), payload(log[2:])) == at(log)
    assert extend(at(log[:2]), payload(log[1:])) == at(log)  # a retry after a lost receipt
    assert extend(at(log), payload(log[3:])) == at(log)  # nothing new


def test_backwards_fork_and_gap_are_refused() -> None:
    log = chain(5)
    other = chain(3, "b", log[:2])
    assert refusal(at(log), payload(log[:4])) == "backwards"
    assert refusal(at(log), payload(other)) == "fork"  # same count, another head
    assert refusal(at(log[:3]), payload(other)) == "fork"  # longer, another middle
    assert refusal(at(log[:3]), payload(other[3:])) == "fork"  # only the new lines shown
    assert refusal(at(log[:2]), payload(log[3:])) == "gap"
    assert refusal(NOTHING, payload(log[1:])) == "gap"


@pytest.mark.parametrize(
    "edit",
    [
        {"lines": []},
        {"lines": "x"},
        {"lines": [1]},
        {"lines": [{}]},
        {"line_count": 4},
        {"head": GENESIS},
        {"lines": [*payload(chain(5))["lines"]][::2]},  # type: ignore[misc]
    ],
)
def test_a_malformed_checkpoint_is_refused(edit: Line) -> None:
    assert refusal(NOTHING, {**payload(chain(5)), **edit}) == "malformed"


def test_an_edited_line_is_refused_even_with_the_gateways_key() -> None:
    sent = payload(chain(3))
    lines = [dict(line) for line in sent["lines"]]  # type: ignore[attr-defined]
    lines[1]["word"] = "edited"
    assert refusal(NOTHING, {**sent, "lines": lines}) == "malformed"


def test_the_published_lab_keys_are_named_as_such() -> None:
    for pem in (GATEWAY_PEM, WITNESS_PEM):
        assert protocol.is_lab_key(public_bytes(load_private_key(pem)))
    assert len(protocol.LAB_PUBLIC_KEYS) == 2


# --- the store --------------------------------------------------------------------------------


def test_the_store_survives_a_restart_and_a_torn_write(tmp_path: Path) -> None:
    path, log = tmp_path / "store.jsonl", chain(5)
    store = WitnessStore(path, WITNESS_KEY)
    store.accept("clausewall", payload(log[:2]))
    store.accept("clausewall", payload(log[2:4]))
    store.accept("clausewall", payload(log[2:4]))  # a retry adds no record
    whole = path.read_bytes()
    assert whole.count(b"\n") == 2
    path.write_bytes(whole + b'{"statement"')  # a crash before the receipt was sent
    again = WitnessStore(path, WITNESS_KEY)
    assert path.read_bytes() == whole
    with pytest.raises(RefusedError):
        again.accept("clausewall", payload(log[:3]))
    (newest,) = read_records(again.latest("clausewall", NONCE), WITNESS_PUBLIC, "clausewall")
    assert newest.checkpoint == at(log[:4])


def test_an_edited_or_reordered_store_is_refused(tmp_path: Path) -> None:
    path, log = tmp_path / "store.jsonl", chain(5)
    store = WitnessStore(path, WITNESS_KEY)
    store.accept("clausewall", payload(log[:2]))
    store.accept("clausewall", payload(log[2:]))
    first, second = path.read_bytes().splitlines(keepends=True)
    for data, why in (
        (second + first, "goes backwards"),
        (first.replace(b'"line_count":2', b'"line_count":1'), "forged"),
        (b"{}\n", "not a signed statement"),
    ):
        path.write_bytes(data)
        with pytest.raises(StoreError, match=why):
            WitnessStore(path, WITNESS_KEY)


def test_a_failed_write_gives_no_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "store.jsonl"
    store = WitnessStore(path, WITNESS_KEY)

    def full(_: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("clausewall.witness.store.os.fsync", full)
    with pytest.raises(StoreError, match="disk full"):
        store.accept("clausewall", payload(chain(1)))
    assert path.read_bytes() == b""
    monkeypatch.undo()
    store.accept("clausewall", payload(chain(1)))  # nothing was remembered: the retry works


# --- the two readers of an export agree -------------------------------------------------------


def _export(tmp_path: Path, log: tuple[Line, ...]) -> bytes:
    store = WitnessStore(tmp_path / "store.jsonl", WITNESS_KEY)
    for cut in (2, 4):
        store.accept("clausewall", payload(log[:cut]))
    return store.export("clausewall", NONCE)


def test_both_readers_judge_a_log_the_same(tmp_path: Path) -> None:
    log = chain(5)
    data = _export(tmp_path, log)
    statements = read_records(data, WITNESS_PUBLIC, "clausewall")
    assert [s.line_count for s in statements] == [2, 4, 4]
    for lines, good in (
        (log, True),
        (log[:4], True),
        (log[:3], False),
        ((), False),
        (chain(5, "b"), False),
        (chain(3, "b", log[:2]), False),
    ):
        heads = [str(line["hash"]) for line in lines]
        mine = rolled_back(statements, heads)
        theirs = check_witness(WitnessEvidence(data, WITNESS_PUBLIC, "clausewall"), heads)
        assert (mine is None, theirs.problems == ()) == (good, good)


@pytest.mark.parametrize("how", ["wrong key", "edited", "cut", "empty", "other log", "replayed"])
def test_both_readers_refuse_bad_data(tmp_path: Path, how: str) -> None:
    log = chain(5)
    heads = [str(line["hash"]) for line in log]
    data = _export(tmp_path, log)
    public, log_id, nonce = WITNESS_PUBLIC, "clausewall", None
    if how == "wrong key":
        public = public_bytes(GATEWAY_KEY)
    elif how == "edited":
        data = data.replace(b'"line_count":2', b'"line_count":1')
    elif how == "cut":
        data = data[:-5]
    elif how == "empty":
        data = b""
    elif how == "other log":
        log_id = "other"
    else:
        nonce = "x" * 32
    checked = check_witness(WitnessEvidence(data, public, log_id, nonce), heads)
    assert checked.problems
    if how != "replayed":  # the nonce is the fetching side's to compare
        with pytest.raises(WitnessError):
            read_records(data, public, log_id)


def test_a_statement_is_not_a_checkpoint_and_the_reverse(tmp_path: Path) -> None:
    sent = payload(chain(2))
    record = json.dumps({"statement": sent, "signature": sign(WITNESS_KEY, sent)}).encode()
    with pytest.raises(WitnessError):
        read_records(record + b"\n", WITNESS_PUBLIC, "clausewall")


def test_a_torn_write_that_cannot_be_undone_spoils_no_later_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Disk full, and the half-written record cannot be cut away at once either."""
    path, log = tmp_path / "store.jsonl", chain(3)
    store = WitnessStore(path, WITNESS_KEY)
    store.accept("clausewall", payload(log[:1]))

    def full(_: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as broken:
        broken.setattr("clausewall.witness.store.os.fsync", full)
        broken.setattr("clausewall.witness.store.os.truncate", lambda *_: full(None))
        for _ in range(2):
            with pytest.raises(StoreError):
                store.accept("clausewall", payload(log[1:2]))
    store.accept("clausewall", payload(log[1:]))
    again = WitnessStore(path, WITNESS_KEY)  # every record still verifies
    assert read_records(again.latest("clausewall", NONCE), WITNESS_PUBLIC, "clausewall")[
        0
    ].checkpoint == at(log)


def test_an_export_does_not_hold_up_a_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reading a long store back takes seconds; the gateway waits two for a receipt."""
    log = chain(3)
    store = WitnessStore(tmp_path / "store.jsonl", WITNESS_KEY)
    store.accept("clausewall", payload(log[:1]))
    reading, go_on = threading.Event(), threading.Event()
    real = protocol.read_record

    def slow(raw: bytes, public: bytes) -> protocol.Statement:
        reading.set()
        assert go_on.wait(5)
        return real(raw, public)

    monkeypatch.setattr("clausewall.witness.store.read_record", slow)
    exported: list[bytes] = []
    exporting = threading.Thread(target=lambda: exported.append(store.export("clausewall", NONCE)))
    exporting.start()
    assert reading.wait(5)
    accepting = threading.Thread(target=store.accept, args=("clausewall", payload(log[1:])))
    accepting.start()
    accepting.join(2)
    held_up = accepting.is_alive()
    go_on.set()
    exporting.join(5)
    accepting.join(5)
    assert not held_up
    assert [s.line_count for s in read_records(exported[0], WITNESS_PUBLIC, "clausewall")] == [1, 1]
