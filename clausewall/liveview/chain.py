"""Keyless check of the audit log's hash chain (docs/CONTRACTS.md section 11).

Recomputes, for every complete line, that it is canonical JSON, that ``seq`` counts up from 0,
that ``prev_hash`` is the previous line's ``hash`` and that ``hash`` is the sha256 of the line
without ``hash`` and ``sig``. It never sees the receipt key, so it cannot check ``sig``: anyone
who can write the file can append lines with correct hashes and made-up signatures, and they pass
this check. Only ``clausewall audit verify`` (with the key) tells a real line from a forged one,
so the page says "consistent", never "verified".

``step`` checks one line against the chain so far; the feed uses it line by line, so it shows
nothing after the first line that breaks the chain (a forged ``seq`` cannot move the page on).

Not shared with ``clausewall.auditcheck.chain``: that check is written to the contract as an
independent second program and always includes the signature; this one must never have a key.
"""

import json
from dataclasses import dataclass

from clausewall.canonical import CanonicalJsonError, canonical_json, sha256_json

GENESIS = "0" * 64
_NOT_HASHED = frozenset({"hash", "sig"})

Line = dict[str, object]


@dataclass(frozen=True)
class Link:
    """Where the chain stands: the ``seq`` the next line must have and the hash it must follow."""

    seq: int = 0
    head: str = GENESIS


START = Link()


@dataclass(frozen=True)
class ChainReport:
    """``lines`` complete lines read; ``problem_line`` (1-based) is the first that breaks.

    ``consistent`` is about hashes only: signatures are never checked here.
    """

    lines: int
    consistent: bool
    problem_line: int | None = None
    problem: str | None = None
    head_seq: int | None = None
    head_hash: str | None = None
    partial_tail: bool = False  # bytes after the last newline: a line still being written


def _parse(raw: bytes) -> Line | str:
    """The line as a canonical JSON object, or why it is not one."""
    try:
        line = json.loads(raw)
    except (ValueError, RecursionError):  # RecursionError: nested deeper than json can read
        return "not valid JSON"
    if not isinstance(line, dict):
        return "not a JSON object"
    try:
        if canonical_json(line) != raw:
            return "not in canonical JSON form (re-serialized or edited)"
    except CanonicalJsonError as exc:
        return f"not canonical JSON: {exc}"
    except RecursionError:
        return "not canonical JSON: nested too deeply"
    return line


def step(raw: bytes, at: Link) -> tuple[Line | None, str | None, Link]:
    """(the line if it extends the chain, why it breaks it otherwise, the chain after it)."""
    line = _parse(raw)
    if isinstance(line, str):
        return None, line, at
    seq = line.get("seq")
    if type(seq) is not int or seq != at.seq:
        return None, f"seq is not {at.seq} (a line missing, inserted or reordered)", at
    if line.get("prev_hash") != at.head:
        return None, "prev_hash is not the previous line's hash", at
    try:
        digest = sha256_json({k: v for k, v in line.items() if k not in _NOT_HASHED})
    except (CanonicalJsonError, RecursionError):  # already canonical above; kept total anyway
        return None, "not canonical JSON", at
    if line.get("hash") != digest:
        return None, "hash does not match the line's content (edited)", at
    return line, None, Link(at.seq + 1, digest)


def check_chain(data: bytes) -> ChainReport:
    """Recompute the hash chain of a whole log; stops at the first broken link."""
    *complete, tail = data.split(b"\n")
    at = START
    for number, raw in enumerate(complete, start=1):
        _, problem, at = step(raw, at)
        if problem is not None:
            return ChainReport(len(complete), False, number, problem, partial_tail=bool(tail))
    return ChainReport(
        lines=len(complete),
        consistent=True,
        head_seq=at.seq - 1 if complete else None,
        head_hash=at.head if complete else None,
        partial_tail=bool(tail),
    )
