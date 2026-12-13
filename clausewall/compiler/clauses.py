"""Split a plain-English runbook into clauses, each with provenance.

Format (docs/CONTRACTS.md section 9): one clause per top-level bullet ``- **<id>** — <sentence>``.
A bullet may wrap over several lines (indented or not); it ends at a blank line, a heading or the
next top-level bullet. Headings, prose and fenced code blocks are ignored.

Errors, not guesses (``ClauseError``, with ``file:line``):
- a top-level list item without a bold id and an em dash (``—``) separator;
- an empty sentence, a duplicate id, or the reserved id ``baseline``;
- a ``**<id>** —`` head anywhere but at the start of a top-level bullet (a "•" bullet, an
  indented item, a heading): a person reads it as a rule, so skipping it would be a silent drop;
- a nested list item under a clause. A sub-bullet may be a qualifier or an exception to its
  parent rule; merging it into the sentence or dropping it would both be guesses, so the author
  must either fold it into the sentence or make it a clause of its own.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from clausewall.canonical import sha256_hex

RESERVED_IDS = frozenset({"baseline"})  # the @clause value of baseline permits

_ITEM = re.compile(r"^(?:[-*+]|\d+[.)])\s+(?P<body>.*)$")
_NESTED_ITEM = re.compile(r"^\s+(?:[-*+]|\d+[.)])\s")
_HEAD = re.compile(r"^\*\*(?P<id>[A-Za-z0-9][A-Za-z0-9_-]*)\*\*\s+—(?P<text>.*)$")
_STRAY_HEAD = re.compile(r"\*\*[A-Za-z0-9][A-Za-z0-9_-]*\*\*\s+—")


class ClauseError(ValueError):
    """The runbook cannot be split without guessing."""


@dataclass(frozen=True)
class Clause:
    id: str
    text: str  # whitespace-normalized sentence
    file: str
    line: int  # 1-based line of the bullet
    sha256: str  # of ``text`` (UTF-8)


def normalize(text: str) -> str:
    return " ".join(text.split())


def _make(file: str, line: int, body: str, more: list[str]) -> Clause:
    head = _HEAD.match(body)
    if head is None:
        raise ClauseError(f"{file}:{line}: bullet must start with '**<id>** — '")
    text = normalize(" ".join([head["text"], *more]))
    if not text:
        raise ClauseError(f"{file}:{line}: clause {head['id']} has an empty sentence")
    return Clause(head["id"], text, file, line, sha256_hex(text.encode("utf-8")))


def split_clauses(markdown: str, file: str) -> tuple[Clause, ...]:
    """Return the clauses of ``markdown`` in order; ``file`` is recorded as provenance."""
    clauses: list[Clause] = []
    open_item: tuple[int, str, list[str]] | None = None  # (line, body, continuation lines)
    in_fence = False

    def close() -> None:
        nonlocal open_item
        if open_item is not None:
            clauses.append(_make(file, *open_item))
            open_item = None

    for number, raw in enumerate(markdown.splitlines(), start=1):
        if raw.lstrip().startswith("```"):
            close()
            in_fence = not in_fence
        elif in_fence:
            continue
        elif _STRAY_HEAD.search(raw) and not _ITEM.match(raw):
            # "• **P1** — ...", an indented "    - **P1** — ..." or a heading: it reads as a rule
            # to a person but is not a top-level bullet, so it would be skipped without a word.
            raise ClauseError(
                f"{file}:{number}: clause-like '**<id>** —' outside a top-level bullet"
            )
        elif item := _ITEM.match(raw):
            close()
            open_item = (number, item["body"], [])
        elif not raw.strip() or raw.startswith("#"):
            close()
        elif open_item is not None:
            if _NESTED_ITEM.match(raw):
                raise ClauseError(f"{file}:{number}: nested list item; fold it into the clause")
            open_item[2].append(raw)
    close()

    seen: set[str] = set()
    for clause in clauses:
        if clause.id in seen or clause.id in RESERVED_IDS:
            raise ClauseError(f"{file}:{clause.line}: duplicate or reserved id {clause.id!r}")
        seen.add(clause.id)
    return tuple(clauses)


def read_clauses(path: Path, root: Path) -> tuple[Clause, ...]:
    """Split the runbook at ``path``; provenance ``file`` is the POSIX path relative to ``root``."""
    file = path.resolve().relative_to(root.resolve()).as_posix()
    return split_clauses(path.read_text(encoding="utf-8"), file)
