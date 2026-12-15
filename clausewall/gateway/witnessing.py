"""The audit log's side of the witness (docs/CONTRACTS.md section 11, residual R7).

``WitnessedLog`` knows how far the witness has signed one log file, and sends it the lines after
that, read back from the file itself."""

import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from clausewall.witness.protocol import (
    MAX_LINES,
    AuditLine,
    Checkpoint,
    Statement,
    WitnessError,
    rolled_back,
)

NOT_WITNESSED = "witness_unavailable"  # the error of a call refused for want of a receipt
_LOG = logging.getLogger("clausewall.audit")


class WitnessPort(Protocol):
    """``clausewall.witness.client.WitnessClient``; both raise WitnessError."""

    def latest(self) -> Statement: ...
    def submit(self, lines: Sequence[AuditLine]) -> Checkpoint: ...


class WitnessedLog:
    """Not thread-safe: the log's own lock covers it."""

    def __init__(self, path: Path, witness: WitnessPort) -> None:
        self._path = path
        self._witness = witness
        self._offset = 0  # bytes of the file the witness has signed
        self.count = 0  # lines the witness has signed

    def resume(self, heads: Sequence[str], sizes: Sequence[int]) -> None:
        """At start: raise WitnessError unless the log still holds everything the witness signed.
        ``heads`` and ``sizes`` are the hash and the byte length of each line."""
        latest = self._witness.latest()
        problem = rolled_back((latest,), heads)
        if problem is not None:
            raise WitnessError(problem)
        self.count = latest.line_count
        self._offset = sum(sizes[: self.count])
        if heads and not self.count:
            _LOG.warning(
                "the witness had no record of %s: its %d lines are enrolled as they are; "
                "anything removed before now cannot be detected", self._path, len(heads),
            )  # fmt: skip

    def catch_up(self, size: int) -> None:
        """Get a receipt for every line up to ``size`` bytes; raises WitnessError."""
        try:
            with self._path.open("rb") as handle:
                handle.seek(self._offset)
                raw = handle.read(size - self._offset).splitlines(keepends=True)
            parsed = [json.loads(line) for line in raw]
        except (OSError, ValueError) as exc:
            raise WitnessError(f"cannot read the lines to witness: {exc}") from exc
        for start in range(0, len(raw), MAX_LINES):
            self.count = self._witness.submit(parsed[start : start + MAX_LINES]).line_count
            self._offset += sum(map(len, raw[start : start + MAX_LINES]))
