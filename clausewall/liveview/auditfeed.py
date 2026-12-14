"""The audit log as the page sees it: feed items read incrementally, plus the chain's integrity.

Lines are read by byte offset, at most ``MAX_READ_BYTES`` per poll, and only up to the last
newline (a line still being written waits for the next poll). If the file is replaced or shrinks
(a new demo run), reading starts over under a new ``generation`` so the page clears its feed.
Every value taken from a line is type-checked and cut to a fixed length: the page renders text
only, but nothing from the log is trusted to be the shape the gateway promised.
"""

import json
import os
import re
import threading
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from clausewall.liveview.chain import ChainReport, check_chain

MAX_READ_BYTES = 1024 * 1024  # per poll
MAX_LOG_BYTES = 32 * 1024 * 1024  # the integrity check reads the whole file, up to this
MAX_ITEMS = 5000  # feed items kept in memory
MAX_EVENTS_PER_POLL = 200
MAX_TEXT = 240
# The operator's demo clock is the narrator, not a participant: its lines are not shown.
HIDDEN_TOOLS = frozenset({"set_clock"})
OUTCOMES = {"allow": "allowed", "deny": "denied", "require_approval": "held"}
_RUNBOOK_LINE = re.compile(r"^- \*\*(?P<id>[A-Za-z0-9]+)\*\* — (?P<text>.+)$")

Item = dict[str, object]


def load_clause_texts(path: Path | None) -> Mapping[str, str]:
    """Clause id -> sentence from the runbook's ``- **P1** — ...`` bullets; none if unreadable."""
    if path is None:
        return {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    found = (_RUNBOOK_LINE.match(line.strip()) for line in lines)
    return {m["id"]: m["text"][:MAX_TEXT] for m in found if m}


def _text(value: object, limit: int = MAX_TEXT) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _texts(value: object, limit: int = 16) -> list[str]:
    if not isinstance(value, list):
        return []
    return [v[:64] for v in value[:limit] if isinstance(v, str)]


def _unbacked(value: object) -> list[Item]:
    if not isinstance(value, list):
        return []
    claims = (c for c in value[:16] if isinstance(c, dict))
    return [{k: _text(c.get(k), 120) for k in ("claim", "kind", "missing")} for c in claims]


def _decision(line: Mapping[str, object], clause_texts: Mapping[str, str]) -> Item | None:
    tool = line.get("tool")
    if tool is None or tool in HIDDEN_TOOLS:  # tool null: POST /sessions, its session line follows
        return None
    outcome = OUTCOMES.get(str(line.get("decision")), "unknown")
    # An allow names the baseline permit; only a refusal or a hold has runbook clauses to show.
    clauses = [] if outcome == "allowed" else _texts(line.get("clauses"))
    return {
        "kind": "decision",
        "outcome": outcome,
        "principal": _text(line.get("principal"), 64),
        "tool": _text(tool, 64),
        "resource": _text(line.get("resource"), 120),
        "reason": _text(line.get("reason"), 120),
        "clauses": [{"id": c, "text": clause_texts.get(c)} for c in clauses],
        "unbacked_claims": _unbacked(line.get("unbacked_claims")),
    }


def _grant(line: Mapping[str, object]) -> Item:
    grant = line.get("grant")
    grant = grant if isinstance(grant, dict) else {}
    return {
        "kind": "grant",
        "grant_type": _text(grant.get("type"), 32),
        "principal": _text(line.get("principal"), 64),
        "tool": _text(grant.get("tool"), 64),
        "resource": _text(grant.get("resource"), 120),
    }


def feed_item(line: Mapping[str, object], clause_texts: Mapping[str, str]) -> Item | None:
    """What the page shows for one audit line, or None for lines it does not show."""
    seq = line.get("seq")
    if type(seq) is not int:
        return None
    match line.get("event"):
        case "decision":
            body = _decision(line, clause_texts)
        case "result":
            body = {
                "kind": "result",
                "ok": line.get("ok") is True,
                "error": _text(line.get("error")),
            }
        case "grant":
            body = _grant(line)
        case "session":
            body = {"kind": "session", "principal": _text(line.get("principal"), 64)}
        case "bundle":
            body = {"kind": "bundle", "ok": line.get("ok") is True}
        case _:
            body = None
    if body is None:
        return None
    common = {"seq": seq, "ts": _text(line.get("ts"), 20), "clock": _text(line.get("clock"), 12)}
    return {**common, "receipt_id": _text(line.get("receipt_id"), 40), **body}


@dataclass(frozen=True)
class _FileId:
    device: int
    inode: int


@dataclass(frozen=True)
class _Stat:
    file_id: _FileId
    size: int
    mtime_ns: int


def _stat(path: Path) -> _Stat | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return _Stat(_FileId(st.st_dev, st.st_ino), st.st_size, st.st_mtime_ns)


class AuditFeed:
    """Thread-safe reader of one audit log. Never writes to it, never holds the receipt key."""

    def __init__(self, path: Path, clause_texts: Mapping[str, str]) -> None:
        self._path = path
        self._clause_texts = clause_texts
        self._lock = threading.Lock()
        self._generation = 0
        self._file_id: _FileId | None = None
        self._offset = 0
        self._lines = 0
        self._items: deque[tuple[int, Item]] = deque(maxlen=MAX_ITEMS)
        self._integrity_key: _Stat | None = None
        self._integrity: Mapping[str, object] = {}

    def _restart(self, file_id: _FileId | None) -> None:
        self._generation += 1
        self._file_id, self._offset, self._lines = file_id, 0, 0
        self._items.clear()

    def _read_new(self, stat: _Stat) -> None:
        if stat.file_id != self._file_id or stat.size < self._offset:
            self._restart(stat.file_id)
        if stat.size == self._offset:
            return
        try:
            with self._path.open("rb") as handle:
                handle.seek(self._offset)
                chunk = handle.read(min(stat.size - self._offset, MAX_READ_BYTES))
        except OSError:
            return
        end = chunk.rfind(b"\n")
        if end < 0:
            return  # no complete line yet
        for raw in chunk[:end].split(b"\n"):
            self._lines += 1
            self._add(raw)
        self._offset += end + 1

    def _add(self, raw: bytes) -> None:
        try:
            line = json.loads(raw)
        except (ValueError, RecursionError):
            return
        item = feed_item(line, self._clause_texts) if isinstance(line, dict) else None
        if item is not None:
            self._items.append((line["seq"], item))

    def events(self, after: int, limit: int = MAX_EVENTS_PER_POLL) -> Mapping[str, object]:
        """Feed items with ``seq > after``, oldest first, at most ``limit``."""
        with self._lock:
            stat = _stat(self._path)
            if stat is None:
                if self._file_id is not None:
                    self._restart(None)
            else:
                self._read_new(stat)
            newer = [item for seq, item in self._items if seq > after]
            return {
                "generation": self._generation,
                "exists": stat is not None,
                "lines": self._lines,
                "events": newer[:limit],
                "more": len(newer) > limit,
            }

    def integrity(self) -> Mapping[str, object]:
        """The whole file's hash chain, recomputed only when the file changed."""
        with self._lock:
            stat = _stat(self._path)
            if stat is None:
                return {"exists": False}
            if stat == self._integrity_key:
                return self._integrity
            self._integrity_key, self._integrity = stat, self._check(stat)
            return self._integrity

    def _check(self, stat: _Stat) -> Mapping[str, object]:
        if stat.size > MAX_LOG_BYTES:
            return {"exists": True, "checked": False, "reason": "log too large for the viewer"}
        try:
            data = self._path.read_bytes()[:MAX_LOG_BYTES]
        except OSError as exc:
            return {"exists": True, "checked": False, "reason": f"cannot read: {exc.strerror}"}
        return {"exists": True, "checked": True, **_report(check_chain(data))}


def _report(report: ChainReport) -> Mapping[str, object]:
    return {
        "lines": report.lines,
        "intact": report.intact,
        "problem_line": report.problem_line,
        "problem": report.problem,
        "head_seq": report.head_seq,
        "head_hash": report.head_hash,
        "partial_tail": report.partial_tail,
    }
