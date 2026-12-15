"""Signed checkpoints of the audit log's head (docs/CONTRACTS.md section 11, residual R7).

A hash chain cannot see its own tail removed: the first N lines of a valid log are a valid log.
So the writer also appends, to a separate append-only *anchor file*, a signed checkpoint
``{line_count, head, ts, bundle_sha256}`` saying "the log had this many lines and this was the
hash of the last one". A log is then *behind its anchors* if it has fewer lines than an anchor
records, or if the line at that position has another hash (a different log was swapped in).

What this buys depends on where the anchor file lives. Beside the log (the default) it catches a
truncated, deleted or older copy of the log restored on its own, and deleting or emptying the
anchor file too (the writer anchors an empty log at once, so a non-empty log without anchors is
refused unless an operator adopts it). Someone who can rewrite both files can still roll them
back together to an earlier anchored state (drop anchor lines, keep the matching prefix of the
log); with the receipt key they can also re-sign anchors for any cut. Only a copy of the anchors
kept where the gateway host cannot write (another directory standing in for an external witness
in the demo, a WORM bucket or a ticket in production) catches that.

Each record is one canonical JSON line; ``sig = HMAC-SHA256(key, "clausewall-anchor-v1:" +
sha256_json(record without sig))``. The prefix keeps an anchor signature from ever being a valid
log-line signature (those sign the bare line hash).
"""

import hashlib
import hmac
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from clausewall.canonical import CanonicalJsonError, canonical_json, sha256_json

KIND = "clausewall-audit-anchor"
VERSION = 1
SUFFIX = ".anchors"
SIG_PREFIX = b"clausewall-anchor-v1:"
GENESIS = "0" * 64
_KEYS = frozenset({"kind", "v", "line_count", "head", "ts", "bundle_sha256", "sig"})


@dataclass(frozen=True)
class Anchor:
    line_count: int  # lines in the log when anchored
    head: str  # hash of line ``line_count`` (1-based), GENESIS for an empty log
    ts: str  # wall-clock UTC time of the checkpoint (never the demo clock)
    bundle_sha256: str | None  # the bundle the last line was written under


@dataclass(frozen=True)
class AnchorScan:
    anchors: tuple[Anchor, ...]
    problems: tuple[str, ...]  # an unreadable, partial, edited or forged anchor line

    @property
    def newest(self) -> Anchor | None:
        return max(self.anchors, key=lambda a: a.line_count, default=None)


def default_anchor_path(log_path: Path) -> Path:
    """``audit.jsonl`` -> ``audit.jsonl.anchors`` in the same directory."""
    return log_path.with_name(log_path.name + SUFFIX)


def now_text() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sign(body: dict[str, object], key: bytes) -> str:
    return hmac.new(key, SIG_PREFIX + sha256_json(body).encode(), hashlib.sha256).hexdigest()


def anchor_bytes(anchor: Anchor, key: bytes) -> bytes:
    """One signed anchor record as a canonical JSON line (with its newline)."""
    body: dict[str, object] = {
        "kind": KIND,
        "v": VERSION,
        "line_count": anchor.line_count,
        "head": anchor.head,
        "ts": anchor.ts,
        "bundle_sha256": anchor.bundle_sha256,
    }
    return canonical_json({**body, "sig": _sign(body, key)}) + b"\n"


def _parse(raw: bytes, key: bytes) -> Anchor | str:
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError):
        return "not valid JSON"
    try:
        if not isinstance(record, dict) or canonical_json(record) != raw:
            return "not a canonical JSON object"
    except CanonicalJsonError:
        return "not a canonical JSON object"
    if record.keys() != _KEYS or record["kind"] != KIND or record["v"] != VERSION:
        return "not an anchor record of this version"
    count, head, ts, bundle = (record[k] for k in ("line_count", "head", "ts", "bundle_sha256"))
    if type(count) is not int or count < 0 or not isinstance(head, str) or not isinstance(ts, str):
        return "line_count/head/ts have the wrong type"
    if bundle is not None and not isinstance(bundle, str):
        return "bundle_sha256 has the wrong type"
    body = {k: v for k, v in record.items() if k != "sig"}
    sig = record["sig"]
    if not isinstance(sig, str) or not hmac.compare_digest(_sign(body, key), sig):
        return "bad signature (wrong key or forged anchor)"
    return Anchor(count, head, ts, bundle)


def scan_anchors(data: bytes, key: bytes) -> AnchorScan:
    """Every anchor record in ``data``; a bad or partial line is a problem, never skipped."""
    *complete, tail = data.split(b"\n")
    anchors: list[Anchor] = []
    problems: list[str] = []
    for number, raw in enumerate(complete, start=1):
        parsed = _parse(raw, key)
        if isinstance(parsed, str):
            problems.append(f"anchor line {number}: {parsed}")
        else:
            anchors.append(parsed)
    if tail:
        problems.append(f"anchor line {len(complete) + 1}: partial last line")
    return AnchorScan(tuple(anchors), tuple(problems))


def read_anchors(path: Path, key: bytes, *, required: bool) -> AnchorScan:
    """Scan the anchor file; a missing file is no anchors unless ``required``. Raises OSError."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        if required:
            raise
        return AnchorScan((), ())
    return scan_anchors(data, key)


def _head_at(heads: Sequence[str], count: int) -> str:
    return heads[count - 1] if count else GENESIS


def behind(anchors: Sequence[Anchor], heads: Sequence[str]) -> tuple[str, ...]:
    """Why the log (``heads[i]`` = hash of line i+1) is behind ``anchors``; () if it is not.

    At most two problems, however many anchors disagree: one if the log is shorter than the
    newest anchor (a cut log is behind every later anchor, and one sentence says it), one for
    the first anchor whose line has another hash (a replaced log disagrees with all of them)."""
    problems: list[str] = []
    beyond = [a for a in anchors if a.line_count > len(heads)]
    if beyond:
        newest = max(beyond, key=lambda a: a.line_count)
        problems.append(
            f"the log has {len(heads)} lines; the anchor at line {newest.line_count} "
            f"({newest.ts}) covers more — the log was truncated or replaced: its tail was "
            "removed or an older copy was restored"
        )
    within = sorted((a for a in anchors if a.line_count <= len(heads)), key=lambda a: a.line_count)
    differ = [a for a in within if _head_at(heads, a.line_count) != a.head]
    if differ:
        first = differ[0]
        actual = _head_at(heads, first.line_count)
        more = f" (and {len(differ) - 1} later anchor(s))" if len(differ) > 1 else ""
        problems.append(
            f"line {first.line_count} is not the line anchored at {first.ts}{more} (head "
            f"{first.head[:12]}…, found {actual[:12]}…): the log was replaced"
        )
    return tuple(problems)


def append_anchor(path: Path, anchor: Anchor, key: bytes) -> None:
    """Append one record durably; a failed write is truncated away. Raises OSError."""
    data = anchor_bytes(anchor, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    size = path.stat().st_size if path.exists() else 0
    try:
        with path.open("ab") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        # only once it is closed: closing may have written more of the failed record
        if path.exists():
            os.truncate(path, size)
        raise
