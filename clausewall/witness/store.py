"""The witness's append-only store: one JSONL file of its own signed statements.

There is no call that removes or rewrites a record. At start every record is verified again and
must extend the one before it for the same log."""

import os
import threading
from collections.abc import Mapping
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from clausewall.canonical import utc_text
from clausewall.signing import public_bytes

from .protocol import (
    NOTHING,
    Checkpoint,
    Statement,
    WitnessError,
    extend,
    read_record,
    statement_record,
)


class StoreError(RuntimeError):
    """The store cannot be read, verified or written."""


def _now() -> str:
    return utc_text(datetime.now(UTC))


class WitnessStore:
    """The newest checkpoint of each log, on disk. Thread-safe; each record is fsynced."""

    def __init__(self, path: Path, key: Ed25519PrivateKey) -> None:
        self._path = path
        self._key = key
        self._lock = threading.Lock()
        self._latest: dict[str, Checkpoint] = {}
        self._torn_at: int | None = None  # where a failed write still has to be cut away
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(exist_ok=True)
            self._load(path.read_bytes())
        except OSError as exc:
            raise StoreError(f"cannot open the witness store {path}: {exc}") from exc

    def _load(self, data: bytes) -> None:
        *lines, tail = data.split(b"\n")
        for number, raw in enumerate(lines, start=1):
            try:
                found = read_record(raw, public_bytes(self._key))
            except WitnessError as exc:
                raise StoreError(f"{self._path} line {number}: {exc}") from exc
            if found.line_count <= self._latest.get(found.log_id, NOTHING).line_count:
                raise StoreError(f"{self._path} line {number}: goes backwards")
            self._latest[found.log_id] = found.checkpoint
        if tail:  # a crash during a write: that receipt was never sent
            os.truncate(self._path, len(data) - len(tail))

    def latest(self, log_id: str, nonce: str) -> bytes:
        """A signed statement, as of now, of the newest checkpoint held (0 lines if none)."""
        with self._lock:
            return self._statement(log_id, self._latest.get(log_id, NOTHING), nonce)

    def accept(self, log_id: str, payload: Mapping[str, object]) -> bytes:
        """Store the checkpoint if it extends the log, and return the receipt. Raises
        RefusedError or StoreError; nothing is stored then."""
        nonce = str(payload["nonce"])
        with self._lock:
            held = self._latest.get(log_id, NOTHING)
            made = extend(held, payload)
            record = self._statement(log_id, made, nonce)
            if made != held:
                self._append(record)
                self._latest[log_id] = made
            return record

    def export(self, log_id: str, nonce: str) -> bytes:
        """Every record of ``log_id``, then a statement as of now: a file to keep elsewhere.
        Only the copy is made under the lock: checking every record takes longer than a gateway
        waits for its receipt."""
        with self._lock:
            try:
                data = self._path.read_bytes()[: self._torn_at]
            except OSError as exc:
                raise StoreError(f"cannot read the witness store: {exc}") from exc
            now = self._statement(log_id, self._latest.get(log_id, NOTHING), nonce)
        public = public_bytes(self._key)
        lines = data.splitlines(keepends=True)
        return b"".join([*(r for r in lines if read_record(r, public).log_id == log_id), now])

    def _statement(self, log_id: str, at: Checkpoint, nonce: str) -> bytes:
        return statement_record(self._key, Statement(log_id, at.line_count, at.head, nonce, _now()))

    def _append(self, record: bytes) -> None:
        try:
            self._cut_torn()
            self._torn_at = self._path.stat().st_size
            with self._path.open("ab") as handle:
                handle.write(record)
                handle.flush()
                os.fsync(handle.fileno())
            self._torn_at = None
        except OSError as exc:
            # only now: closing the file may have written more of the failed record
            with suppress(OSError):
                self._cut_torn()
            raise StoreError(f"cannot write the witness store: {exc}") from exc

    def _cut_torn(self) -> None:
        """Cut away what a failed write left; until that works, nothing is written after it."""
        if self._torn_at is not None:
            os.truncate(self._path, self._torn_at)
            self._torn_at = None
