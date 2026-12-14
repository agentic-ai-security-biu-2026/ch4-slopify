"""Independent check of a log against its anchor file (docs/CONTRACTS.md section 11, R7).

Written from the contract, not imported from the gateway. An anchor record is one canonical JSON
line ``{"kind": "clausewall-audit-anchor", "v": 1, "line_count", "head", "ts", "bundle_sha256",
"sig"}`` with ``sig = HMAC-SHA256(key, "clausewall-anchor-v1:" + sha256_json(record without
sig))``. A log is behind an anchor when it has fewer than ``line_count`` lines, or its line
``line_count`` does not have the hash ``head``.
"""

import hashlib
import hmac
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from clausewall.canonical import CanonicalJsonError, canonical_json, sha256_json

from .model import LOG_RULE, AuditCheckInputError, Violation

_KEYS = frozenset({"kind", "v", "line_count", "head", "ts", "bundle_sha256", "sig"})
_PREFIX = b"clausewall-anchor-v1:"
_GENESIS = "0" * 64


@dataclass(frozen=True)
class Anchored:
    """What the anchors say: how many were read, the newest ``line_count``, and violations."""

    count: int
    newest: int | None
    problems: tuple[Violation, ...]


def _record(raw: bytes, key: bytes) -> tuple[int, str, str] | str:
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or canonical_json(value) != raw:
            return "not a canonical JSON object"
    except (ValueError, RecursionError, CanonicalJsonError):
        return "not a canonical JSON object"
    if value.keys() != _KEYS or value["kind"] != "clausewall-audit-anchor" or value["v"] != 1:
        return "not an anchor record of version 1"
    count, head, ts = value["line_count"], value["head"], value["ts"]
    if type(count) is not int or count < 0 or not isinstance(head, str) or not isinstance(ts, str):
        return "line_count/head/ts have the wrong type"
    body = {k: v for k, v in value.items() if k != "sig"}
    expected = hmac.new(key, _PREFIX + sha256_json(body).encode(), hashlib.sha256).hexdigest()
    sig = value["sig"]
    if not isinstance(sig, str) or not hmac.compare_digest(expected, sig):
        return "bad signature (wrong key or forged anchor)"
    return count, head, ts


def read_anchor_file(path: Path) -> bytes:
    """The anchor file's bytes; read it before the log, so that an anchor the gateway writes
    meanwhile never covers lines that were not read. Raises AuditCheckInputError."""
    try:
        return path.read_bytes()
    except OSError as exc:
        raise AuditCheckInputError(f"cannot read anchor file {path}: {exc}") from exc


def check_anchors(path: Path, key: bytes, heads: Sequence[str]) -> Anchored:
    """``heads[i]`` is the hash of log line i+1. Raises AuditCheckInputError if unreadable."""
    return check_anchor_bytes(read_anchor_file(path), key, heads)


def _behind(records: Sequence[tuple[int, str, str]], heads: Sequence[str]) -> list[Violation]:
    """At most two violations however many anchors disagree: the log is shorter than the newest
    anchor (one sentence for all of them), and the first anchor whose line has another hash."""
    found: list[Violation] = []
    beyond = [r for r in records if r[0] > len(heads)]
    if beyond:
        count, _, ts = max(beyond)
        found.append(
            Violation(
                LOG_RULE,
                max(len(heads), 1),
                f"the log has {len(heads)} lines; the anchor at line {count} ({ts}) covers "
                "more — the log was truncated or replaced: its tail was removed or an older "
                "copy was restored",
            )
        )
    differ = sorted(
        r for r in records if r[0] <= len(heads) and (heads[r[0] - 1] if r[0] else _GENESIS) != r[1]
    )
    if differ:
        count, _, ts = differ[0]
        more = f" (and {len(differ) - 1} later anchor(s))" if len(differ) > 1 else ""
        found.append(
            Violation(
                LOG_RULE,
                max(count, 1),
                f"line {count} is not the line anchored at {ts}{more}: the log was replaced",
            )
        )
    return found


def check_anchor_bytes(data: bytes, key: bytes, heads: Sequence[str]) -> Anchored:
    """A bad anchor line is a ``log`` violation on line 1 of the log (it is about the log as a
    whole); so is a log behind its anchors, on the line the anchor names (or 1)."""
    *complete, tail = data.split(b"\n")
    problems: list[Violation] = []
    records: list[tuple[int, str, str]] = []
    for number, raw in enumerate(complete, start=1):
        parsed = _record(raw, key)
        if isinstance(parsed, str):
            problems.append(Violation(LOG_RULE, 1, f"anchor line {number}: {parsed}"))
        else:
            records.append(parsed)
    problems.extend(_behind(records, heads))
    if tail:
        problems.append(Violation(LOG_RULE, 1, f"anchor line {len(complete) + 1}: partial"))
    if not complete and not tail:
        problems.append(Violation(LOG_RULE, 1, "the anchor file holds no anchors"))
    newest = max((count for count, _, _ in records), default=None)
    return Anchored(len(records), newest, tuple(problems))
