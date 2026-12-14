"""Split a plain-English runbook into clauses, each with provenance.

Format (docs/CONTRACTS.md section 9): one clause per top-level bullet ``- **<id>** — <sentence>``.
A bullet may wrap over several lines (indented or not); it ends at a heading, the next top-level
bullet, or a blank line followed by a line that is not indented under it. As in CommonMark, a line
indented under the bullet (at least as far as its text) after a blank line is a further paragraph
of the same item: it is joined to the sentence, which must then parse or is refused, so "No agent
may deploy.\n\n  Unless two engineers approved ..." is never read as the first sentence alone.
Headings, prose, one-line HTML comments (never rendered) and fenced code blocks are ignored,
except a prose line that reads as a rule
(it has "may", "must", "never", "unless", "forbidden", ... ): a person reads it as one, so
skipping it would be a silent drop, and it is refused (make it a bullet or reword it).

Errors, not guesses (``ClauseError``, with ``file:line``):
- a top-level list item without a bold id and an em dash (``—``) separator;
- an empty sentence, a duplicate id, or the reserved id ``baseline``;
- a ``**<id>** —`` head anywhere but at the start of a top-level bullet (a "•" bullet, an
  indented item, a heading): a person reads it as a rule, so skipping it would be a silent drop;
- text after a blank line under a sub-list, or under a bullet but indented less than its text
  (it cannot be attached to one sentence without a guess);
- a nested list item under a clause. A sub-bullet may be a qualifier or an exception to its
  parent rule; merging it into the sentence or dropping it would both be guesses, so the author
  must either fold it into the sentence or make it a clause of its own.

One list is read, because it has a single meaning: a parent that ends in a bare prohibition and a
colon ("No agent may:", "During a change freeze, agents must not:"), with one level of sub-bullets
that each complete it. "No agent may: A; B" forbids A and forbids B, so each sub-bullet becomes a
clause of its own, ``<id>-1``, ``<id>-2`` ..., whose sentence is the parent's words followed by the
sub-bullet's (and is what the read-back signs). A parent with a condition ("unless", "without",
"only", "except", "if") is not split: "unless: A; B" may mean A and B or A or B. Text after the
list, a deeper level, or a sub-bullet under any other parent is still an error.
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
_SUB_ITEM = re.compile(r"^(?P<indent>\s+)(?:[-*+]|\d+[.)])\s+(?P<body>.*)$")
# a parent a list completes: a bare prohibition, then a colon
_LIST_STEM = re.compile(
    r"^(?P<stem>.*\b(?:may|shall|may not|must not|shall not|cannot|can not|must never|may never"
    r"|can never|never|do not|don't|not allowed to|not permitted to|prohibited from"
    r"|forbidden to|forbidden from))\s*:$",
    re.IGNORECASE,
)
_CONDITION = re.compile(r"\b(?:unless|without|only|except|if|but)\b", re.IGNORECASE)
_COMMENT = re.compile(r"\s*<!--(?:(?!-->).)*-->\s*")
# a prose line a person reads as a rule: a modal, a negation of permission, or a condition
_RULE_WORDS = re.compile(
    r"\b(?:may|must|mustn['\u2019]?t|shall|never|cannot|can['\u2019]?t|unless|except|forbidden"
    r"|prohibited|banned|not allowed|not permitted|only if|requires? approval)\b",
    re.IGNORECASE,
)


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


def _list_stem(file: str, line: int, body: str, more: list[str]) -> tuple[str, str]:
    """(id, stem) of a parent a list of sub-bullets completes; else a ``ClauseError``."""
    parent = _make(file, line, body, more)
    stem = _LIST_STEM.match(parent.text)
    if stem is None or _CONDITION.search(parent.text):
        raise ClauseError(f"{file}:{line}: nested list item; fold it into the clause")
    return parent.id, stem["stem"]


def _list_clauses(
    file: str, head: tuple[str, str], subs: list[tuple[int, list[str]]]
) -> list[Clause]:
    clause_id, stem = head
    out = []
    for index, (line, parts) in enumerate(subs, start=1):
        item = re.sub(r"(?:[\s;,.]|\b(?:or|and)\b)+$", "", normalize(" ".join(parts)))
        if not item:
            raise ClauseError(f"{file}:{line}: empty list item")
        text = f"{stem} {item}."
        out.append(Clause(f"{clause_id}-{index}", text, file, line, sha256_hex(text.encode())))
    return out


def _prose(file: str, number: int, raw: str, after_clause: bool) -> None:
    """A prose line outside any bullet: ignored, unless a person would read it as a rule."""
    word = _RULE_WORDS.search(raw)
    if word is None:
        return
    where = (
        "text after a clause, after a blank line and not indented under its bullet"
        if after_clause
        else "outside any bullet"
    )
    raise ClauseError(
        f"{file}:{number}: this line reads as a rule ('{word.group()}') but is {where}, so it "
        "would be ignored. "
        "Make it a bullet ('- **<id>** — <sentence>'), indent it under the bullet it belongs to "
        "(at least as far as the bullet's text), or reword it so it states no rule."
    )


def split_clauses(markdown: str, file: str) -> tuple[Clause, ...]:
    """Return the clauses of ``markdown`` in order; ``file`` is recorded as provenance."""
    clauses: list[Clause] = []
    open_item: tuple[int, str, list[str]] | None = None  # (line, body, continuation lines)
    subs: list[tuple[int, list[str]]] = []  # the open item's sub-bullets: (line, text lines)
    sub_indent = 0
    content = 0  # the column where the open item's text starts (CommonMark's content indent)
    blank = False  # a blank line since the open item's last line
    closed = False  # a clause was just closed by a blank line, and only blank lines since
    in_fence = False

    def close() -> None:
        nonlocal open_item, blank
        if open_item is not None and subs:
            clauses.extend(_list_clauses(file, _list_stem(file, *open_item), subs))
            subs.clear()
        elif open_item is not None:
            clauses.append(_make(file, *open_item))
        open_item, blank = None, False

    for number, raw in enumerate(markdown.splitlines(), start=1):
        indent = len(raw) - len(raw.lstrip())
        if raw.lstrip().startswith("```"):
            close()
            in_fence, closed = not in_fence, False
            continue
        if in_fence:
            continue
        if _STRAY_HEAD.search(raw) and not _ITEM.match(raw):
            # "• **P1** — ...", an indented "    - **P1** — ..." or a heading: it reads as a rule
            # to a person but is not a top-level bullet, so it would be skipped without a word.
            raise ClauseError(
                f"{file}:{number}: clause-like '**<id>** —' outside a top-level bullet"
            )
        if item := _ITEM.match(raw):
            close()
            open_item, content, closed = (number, item["body"], []), item.start("body"), False
            continue
        if not raw.strip():
            blank = blank or open_item is not None
            continue
        if _COMMENT.fullmatch(raw):
            continue  # a one-line HTML comment is never rendered, so never read as a rule
        if raw.startswith("#"):
            close()
            closed = False
            continue
        if open_item is not None and blank and indent < content:
            # after a blank line, a line not indented under the bullet ends it (CommonMark)
            close()
            closed = True
        if open_item is None:
            _prose(file, number, raw, closed)
            closed = False
            continue
        if blank and subs and _SUB_ITEM.match(raw) is None:
            raise ClauseError(
                f"{file}:{number}: text after a blank line under a list; fold it into the "
                "clause or make it a clause"
            )
        blank = False
        sub = _SUB_ITEM.match(raw)
        if sub is not None and (not subs or indent == sub_indent):
            if not subs:
                _list_stem(file, *open_item)  # only a bare prohibition takes a list
                sub_indent = indent
            subs.append((number, [sub["body"]]))
        elif _NESTED_ITEM.match(raw):
            raise ClauseError(f"{file}:{number}: nested list item; fold it into the clause")
        elif subs and indent > sub_indent:
            subs[-1][1].append(raw)  # a sub-bullet wrapped over several lines
        elif subs:
            raise ClauseError(f"{file}:{number}: text after a list; make it a clause")
        else:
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
