"""Keyless check of the audit log's hash chain (docs/CONTRACTS.md section 11).

Recomputes, for every complete line, that it is canonical JSON, that ``seq`` counts up from 0,
that ``prev_hash`` is the previous line's ``hash`` and that ``hash`` is the sha256 of the line
without ``hash`` and ``sig``. It never sees the receipt key, so it cannot check ``sig``: a forger
who rewrites the whole chain from the edited line onwards passes this check and fails
``clausewall audit verify``. That is why the page says what it checked and what it did not.
"""

import json
from dataclasses import dataclass

from clausewall.canonical import CanonicalJsonError, canonical_json, sha256_json

GENESIS = "0" * 64
_NOT_HASHED = frozenset({"hash", "sig"})


@dataclass(frozen=True)
class ChainReport:
    """``lines`` complete lines read; ``problem_line`` (1-based) is the first that breaks."""

    lines: int
    intact: bool
    problem_line: int | None = None
    problem: str | None = None
    head_seq: int | None = None
    head_hash: str | None = None
    partial_tail: bool = False  # bytes after the last newline: a line still being written


def _link_problem(raw: bytes, seq: int, prev: str) -> tuple[str | None, str]:
    """(why this line breaks the chain or None, its hash)."""
    try:
        line = json.loads(raw)
    except ValueError:
        return "not valid JSON", prev
    if not isinstance(line, dict):
        return "not a JSON object", prev
    try:
        if canonical_json(line) != raw:
            return "not in canonical JSON form (re-serialized or edited)", prev
        digest = sha256_json({k: v for k, v in line.items() if k not in _NOT_HASHED})
    except CanonicalJsonError as exc:
        return f"not canonical JSON: {exc}", prev
    stated = line.get("hash")
    if type(line.get("seq")) is not int or line["seq"] != seq:
        return f"seq is not {seq} (a line missing, inserted or reordered)", prev
    if line.get("prev_hash") != prev:
        return "prev_hash is not the previous line's hash", prev
    if stated != digest:
        return "hash does not match the line's content (edited)", prev
    return None, digest


def check_chain(data: bytes) -> ChainReport:
    """Verify the hash chain of a whole log; stops at the first broken link."""
    *complete, tail = data.split(b"\n")
    seq, head = 0, GENESIS
    for number, raw in enumerate(complete, start=1):
        problem, digest = _link_problem(raw, seq, head)
        if problem is not None:
            return ChainReport(len(complete), False, number, problem, partial_tail=bool(tail))
        seq, head = seq + 1, digest
    return ChainReport(
        lines=len(complete),
        intact=True,
        head_seq=seq - 1 if complete else None,
        head_hash=head if complete else None,
        partial_tail=bool(tail),
    )
