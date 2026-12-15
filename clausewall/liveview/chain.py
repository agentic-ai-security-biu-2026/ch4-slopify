"""Keyless check of the audit log's hash chain (docs/CONTRACTS.md section 11).

Recomputes, for every complete line, that it is canonical JSON, that ``seq`` counts up from 0,
that ``prev_hash`` is the previous line's ``hash`` and that ``hash`` is the sha256 of the line
without ``hash`` and ``sig``. It never sees the receipt key, so it cannot check ``sig``: anyone
who can write the file can append lines with correct hashes and made-up signatures, and they pass
this check. Only ``clausewall audit verify`` (with the key) tells a real line from a forged one,
so the page says "consistent", never "verified". What the separate witness signed about these
hashes can be checked without a secret: ``clausewall.liveview.witnessed``.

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


@dataclass(frozen=True)
class Progress:
    """How far a log has been checked: ``size`` bytes, whose lines have the hashes ``heads``. What
    comes after them is in ``lines``, ``problem`` and ``partial_tail`` only."""

    size: int = 0
    at: Link = START
    heads: tuple[str, ...] = ()
    lines: int = 0
    problem: str | None = None
    partial_tail: bool = False


def extend(data: bytes, done: Progress) -> Progress:
    """Check the lines of ``data`` after its first ``done.size`` bytes, which the caller knows are
    the ones already checked. Stops at the first broken link; the next call tries it again."""
    *complete, tail = data[done.size :].split(b"\n")
    size, at, problem = done.size, done.at, None
    heads: list[str] = []
    for raw in complete:
        _, problem, at = step(raw, at)
        if problem is not None:
            break
        heads.append(at.head)
        size += len(raw) + 1
    lines = len(done.heads) + len(complete)
    return Progress(size, at, (*done.heads, *heads), lines, problem, bool(tail))


def report(progress: Progress) -> ChainReport:
    good = len(progress.heads)
    if progress.problem is not None:
        return ChainReport(
            progress.lines, False, good + 1, progress.problem, partial_tail=progress.partial_tail
        )
    return ChainReport(
        lines=progress.lines,
        consistent=True,
        head_seq=good - 1 if good else None,
        head_hash=progress.at.head if good else None,
        partial_tail=progress.partial_tail,
    )


def check_chain(data: bytes) -> ChainReport:
    """Recompute the hash chain of a whole log; stops at the first broken link."""
    return report(extend(data, Progress()))
