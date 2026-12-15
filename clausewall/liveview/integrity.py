"""Whether the audit log still is what was recorded: its hash chain, and the witness's signatures.

Both files are read whole when either changed, and the part already checked is compared by hash, so
a line edited after it was checked is noticed at once; only what is new is parsed and verified.
The statements are read before the log: the gateway writes a line before the witness signs it, so
a log read later holds every line they name."""

import threading
from collections.abc import Mapping
from pathlib import Path

from clausewall.liveview import witnessed
from clausewall.liveview.chain import Progress, extend, report
from clausewall.liveview.files import Prefix, Stat, UnreadableError, read_whole, stat_of
from clausewall.liveview.witnessed import Signed, WitnessSource, read_statements, verdict

VERIFY_HINT = "line HMACs and anchors need the gateway's secret key: run `clausewall audit verify`"

Report = Mapping[str, object]


class LogCheck:
    """Thread-safe. Holds no secret: ``witness`` has a public key."""

    def __init__(self, path: Path, witness: WitnessSource | None = None) -> None:
        self._path, self._witness = path, witness
        self._lock = threading.Lock()
        self._checked = Prefix()
        self._chain = Progress()
        self._signed = Signed()
        self._key: tuple[Stat | None, Stat | None] | None = None
        self._report: Report = {}
        self._unreadable = False  # then the next poll tries again

    def integrity(self) -> Report:
        """The state of the log as it is now; computed only when one of the files changed."""
        with self._lock:
            # taken before reading: a change meanwhile is seen at the next poll
            key = (stat_of(self._witness.path) if self._witness else None, stat_of(self._path))
            if key != self._key:
                self._unreadable = False
                self._report = self._look(exists=key[1] is not None)
                self._key = None if self._unreadable else key
            return self._report

    def _look(self, exists: bool) -> Report:
        statements, unreadable = b"", None
        if self._witness is not None:
            try:
                statements = read_whole(self._witness.path)
            except UnreadableError as exc:
                self._unreadable, unreadable = True, f"the witness's statements: {exc}"
        try:
            data = read_whole(self._path) if exists else b""
        except UnreadableError as exc:
            self._unreadable = True
            return {
                "exists": True,
                "checked": False,
                "reason": f"the log: {exc}",
                "signatures": _not_checked("the log was not read"),
            }
        self._read(data)
        if unreadable is not None:
            signatures = _not_checked(unreadable)
        elif self._chain.problem is not None:
            signatures = _not_checked("the hash chain is broken")
        else:
            signatures = self._signatures(statements)
        if not exists:
            return {"exists": False, "signatures": signatures}
        return {"exists": True, "checked": True, **_chain(self._chain), "signatures": signatures}

    def _read(self, data: bytes) -> None:
        if not self._checked.starts(data):  # another log, or a checked line was edited
            self._chain, self._signed = Progress(), Signed()
        self._chain = extend(data, self._chain)
        self._checked = Prefix.of(data, self._chain.size)

    def _signatures(self, statements: bytes) -> dict[str, object]:
        if self._witness is None:
            return verdict(None, None, 0)
        self._signed = read_statements(self._witness, statements, self._chain.heads, self._signed)
        return verdict(
            self._witness, self._signed, self._chain.lines, partial_tail=self._chain.partial_tail
        )


def _not_checked(why: str) -> dict[str, object]:
    return {"state": witnessed.NOT_CHECKED, "detail": why}


def _chain(progress: Progress) -> Report:
    """Says what was recomputed; "consistent" is about hashes only."""
    found = report(progress)
    return {
        "lines": found.lines,
        "hash_chain": "consistent" if found.consistent else "broken",
        "note": VERIFY_HINT,
        "problem_line": found.problem_line,
        "problem": found.problem,
        "head_seq": found.head_seq,
        "head_hash": found.head_hash,
        "partial_tail": found.partial_tail,
    }
