"""The audit log as the page sees it: feed items read incrementally, plus the chain's integrity.

Lines are read by byte offset, at most ``MAX_READ_BYTES`` per poll, and only up to the last
newline (a line still being written waits for the next poll). If the file is replaced or shrinks
(a new demo run), reading starts over under a new ``generation`` so the page clears its feed.
Every value taken from a line is type-checked and cut to a fixed length: the page renders text
only, but nothing from the log is trusted to be the shape the gateway promised.

Each line is checked against the hash chain as it is read (``chain.step``). The first line that
breaks it stops the feed: nothing after it is shown, and the poll reports where and why. So a
line with a forged ``seq`` or a spliced-in line never reaches the page, and the page's ``after``
cursor only ever moves one real ``seq`` at a time. Signatures are not checked here (no key).
"""

import os
import threading
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from clausewall.liveview.chain import START, ChainReport, Line, check_chain, step
from clausewall.liveview.sentences import NONE, SignedSentences
from clausewall.printable import printable

MAX_READ_BYTES = 1024 * 1024  # per poll
MAX_LOG_BYTES = 32 * 1024 * 1024  # the integrity check reads the whole file, up to this
MAX_ITEMS = 5000  # feed items kept in memory
MAX_EVENTS_PER_POLL = 200
# The operator's demo clock is the narrator, not a participant: its lines are not shown.
HIDDEN_TOOLS = frozenset({"set_clock"})
OUTCOMES = {"allow": "allowed", "deny": "denied", "require_approval": "held"}

Item = dict[str, object]


MAX_TEXT = 240
MAX_REASON = 400  # the gateway's fixed reasons for a P4 denial, shown whole
VERIFY_HINT = "signatures not checked here: run `clausewall audit verify`"


def _text(value: object, limit: int = MAX_TEXT) -> str | None:
    """A string field cut to ``limit`` with non-printable characters escaped (``printable``)."""
    return printable(value[:limit]) if isinstance(value, str) else None


def _texts(value: object, limit: int = 16) -> list[str]:
    if not isinstance(value, list):
        return []
    return [printable(v[:64]) for v in value[:limit] if isinstance(v, str)]


def _tool_shown(line: Mapping[str, object]) -> str | None:
    """The tool, or for a name outside the catalog (never logged) its length and hash."""
    tool = line.get("tool")
    if isinstance(tool, str):
        return _text(tool, 64)
    sha, length = line.get("tool_sha256"), line.get("tool_length")
    if isinstance(sha, str):
        return f"unknown tool ({printable(length)} chars, sha256 {printable(sha[:12])})"
    return None


def _unbacked(value: object) -> list[Item]:
    if not isinstance(value, list):
        return []
    claims = (c for c in value[:16] if isinstance(c, dict))
    return [{k: _text(c.get(k), MAX_REASON) for k in ("claim", "kind", "missing")} for c in claims]


def _clause(clause_id: str, line: Mapping[str, object], sentences: SignedSentences) -> Item:
    text, why = sentences.lookup(clause_id, line.get("bundle_sha256"))
    return {"id": clause_id, "text": text, "why": why}


def _decision(line: Mapping[str, object], sentences: SignedSentences) -> Item | None:
    tool = _tool_shown(line)
    if tool is None or tool in HIDDEN_TOOLS:  # tool null: POST /sessions, its session line follows
        return None
    outcome = OUTCOMES.get(str(line.get("decision")), "unknown")
    # An allow names the baseline permit; only a refusal or a hold has runbook clauses to show.
    clauses = [] if outcome == "allowed" else _texts(line.get("clauses"))
    return {
        "kind": "decision",
        "outcome": outcome,
        "principal": _text(line.get("principal"), 64),
        "tool": tool,
        # a SQL call evaluated as another tool says so, and why (CONTRACTS.md 6.1)
        "evaluated_as": _text(line.get("evaluated_as"), 64),
        "evaluated_because": _text(line.get("evaluated_because"), 120),
        "resource": _text(line.get("resource"), 120),
        "reason": _text(line.get("reason"), 120),
        "clauses": [_clause(c, line, sentences) for c in clauses],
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
        "evaluated_as": _text(grant.get("evaluated_as"), 64),
        "evaluated_because": _text(grant.get("evaluated_because"), 120),
        "resource": _text(grant.get("resource"), 120),
        "args_sha256": _text(grant.get("args_sha256"), 64),
    }


def feed_item(line: Mapping[str, object], sentences: SignedSentences = NONE) -> Item | None:
    """What the page shows for one audit line, or None for lines it does not show."""
    seq = line.get("seq")
    if type(seq) is not int:
        return None
    match line.get("event"):
        case "decision":
            body = _decision(line, sentences)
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

    def __init__(self, path: Path, sentences: SignedSentences = NONE) -> None:
        self._path = path
        self._sentences = sentences
        self._lock = threading.Lock()
        self._generation = 0
        self._file_id: _FileId | None = None
        self._offset = 0
        self._lines = 0
        self._link = START
        self._broken: Mapping[str, object] | None = None  # the first line that broke the chain
        self._items: deque[tuple[int, Item]] = deque(maxlen=MAX_ITEMS)
        self._integrity_key: _Stat | None = None
        self._integrity: Mapping[str, object] = {}

    def _restart(self, file_id: _FileId | None) -> None:
        self._generation += 1
        self._file_id, self._offset, self._lines = file_id, 0, 0
        self._link, self._broken = START, None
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
        if self._broken is not None:
            return  # nothing after a broken link is shown
        line, problem, self._link = step(raw, self._link)
        if problem is not None or line is None:
            self._broken = {"line": self._lines, "problem": problem}
            return
        self._show(line)

    def _show(self, line: Line) -> None:
        item = feed_item(line, self._sentences)
        if item is not None:
            self._items.append((self._link.seq - 1, item))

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
                "broken": self._broken,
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
    """Says what was recomputed and, as plainly, what was not: never "verified" or "intact"."""
    return {
        "lines": report.lines,
        "hash_chain": "consistent" if report.consistent else "broken",
        "signatures_checked": False,
        "note": VERIFY_HINT,
        "problem_line": report.problem_line,
        "problem": report.problem,
        "head_seq": report.head_seq,
        "head_hash": report.head_hash,
        "partial_tail": report.partial_tail,
    }
