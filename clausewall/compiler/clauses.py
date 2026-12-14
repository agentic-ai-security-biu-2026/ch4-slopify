"""Split a plain-English runbook into clauses, each with provenance.

Format (docs/CONTRACTS.md section 9): one clause per top-level bullet ``- **<id>** — <sentence>``.
A bullet may wrap over several lines (indented or not); it ends at a heading, the next top-level
bullet, or a blank line followed by a line that is not indented under it. As in CommonMark, a line
indented under the bullet (at least as far as its text) after a blank line is a further paragraph
of the same item: it is joined to the sentence, which must then parse or is refused, so "No agent
may deploy.\n\n  Unless two engineers approved ..." is never read as the first sentence alone.
Headings, prose, HTML comments (never rendered) and fenced code blocks are ignored, except
where ignoring them would make the compiled rules differ from what a reviewer sees rendered
(``markdown_blocks.py`` holds the CommonMark rules used):
- a prose line or heading that reads as a rule ("may", "must", "never", "unless", "forbidden",
  "exempt", ...), or that names a tier ("staging", "prod" ...), an operation ("delete",
  "deploying" ...) or the id of a clause given above it ("R1 also covers ..."), a table row
  included: a person reads it as part of a rule, so it is refused, never skipped. ``#word``
  without a space is text, not a heading (so under a bullet it is part of the sentence);
- a code fence (``` or ~~~) is closed only by the same character at least as long; a fence never
  closed, or a fence inside a clause, is refused, and a bullet inside a fence is never a rule;
- an HTML comment or tag, or strikethrough (``~~``), inside a clause is refused, as is a rule
  bullet inside a multi-line comment, a comment never closed, text after ``-->`` on its line,
  and text right after a one-line comment that ends a clause (it is not part of the rule when
  rendered). A one-line comment on its own line after a clause is skipped
  (``clausewall suggest`` keeps the original sentence in one).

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
from clausewall.compiler.markdown_blocks import (
    Fence,
    fence_closes,
    fence_open,
    is_comment_line,
    is_fence_like,
    is_heading,
    markup,
    names_rule_subject,
    opens_comment_block,
    opens_inline_comment,
)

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
# a prose line a person reads as a rule: a modal, a negation of permission, or a condition
_RULE_WORDS = re.compile(
    r"\b(?:may|must|mustn['\u2019]?t|shall|never|cannot|can['\u2019]?t|unless|except|forbidden"
    r"|prohibited|banned|not allowed|not permitted|only if|requires? approval"
    r"|exempt(?:s|ed|ion|ions)?)\b",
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


def _ids(clause_id: str) -> set[str]:
    """``clause_id`` and, for a clause split from a list (``P9-1``), its parent's id."""
    return {clause_id, clause_id.rsplit("-", 1)[0]} if "-" in clause_id else {clause_id}


class _Splitter:
    """One pass over the lines; every structure it cannot map 1:1 to a clause is an error."""

    def __init__(self, file: str) -> None:
        self.file = file
        self.clauses: list[Clause] = []
        self.ids: set[str] = set()  # clause ids given so far (prose naming one is refused)
        self.open_item: tuple[int, str, list[str]] | None = None  # (line, body, continuation)
        self.subs: list[tuple[int, list[str]]] = []  # the open item's sub-bullets
        self.sub_indent = 0
        self.content = 0  # the column where the open item's text starts (CommonMark)
        self.blank = False  # a blank line since the open item's last line
        self.closed = False  # a clause was just closed by a blank line, only blanks since
        self.fence: Fence | None = None  # an open fenced code block
        self.comment = 0  # line of an open multi-line HTML comment (0: none)
        self.after_comment = ""  # id of the clause a one-line comment just ended

    def error(self, number: int, message: str) -> ClauseError:
        return ClauseError(f"{self.file}:{number}: {message}")

    def open_id(self) -> str:
        head = _HEAD.match(self.open_item[1]) if self.open_item else None
        return head["id"] if head else "?"

    def close(self) -> None:
        if self.open_item is not None and self.subs:
            new = _list_clauses(self.file, _list_stem(self.file, *self.open_item), self.subs)
            self.subs.clear()
        elif self.open_item is not None:
            new = [_make(self.file, *self.open_item)]
        else:
            new = []
        self.clauses.extend(new)
        for clause in new:
            self.ids |= _ids(clause.id)
        self.open_item, self.blank = None, False

    def inside(self, indent: int) -> bool:
        """A line at ``indent`` would belong to the open clause (CommonMark containment)."""
        return self.open_item is not None and indent >= self.content

    def line(self, number: int, raw: str) -> None:
        if self.fence is not None:
            if fence_closes(self.fence, raw):
                self.fence = None
            return  # a line inside a fence is code, never a rule
        if self.comment:
            self.in_comment(number, raw)
            return
        indent = len(raw) - len(raw.lstrip())
        if is_fence_like(raw) and self.fence_line(number, raw, indent):
            return
        if self.comment_line(number, raw, indent):
            return
        after, self.after_comment = self.after_comment, ""
        if _STRAY_HEAD.search(raw) and not _ITEM.match(raw):
            # "• **P1** — ...", an indented "    - **P1** — ..." or a heading: it reads as a rule
            # to a person but is not a top-level bullet, so it would be skipped without a word.
            raise self.error(number, "clause-like '**<id>** —' outside a top-level bullet")
        if item := _ITEM.match(raw):
            self.close()
            self.no_markup(number, item["body"], "this clause")
            self.open_item, self.content = (number, item["body"], []), item.start("body")
            self.closed = False
            return
        if not raw.strip():
            self.blank = self.blank or self.open_item is not None
            return
        if is_heading(raw):
            self.heading(number, raw, indent)
            return
        if self.open_item is not None and self.blank and indent < self.content:
            # after a blank line, a line not indented under the bullet ends it (CommonMark)
            self.close()
            self.closed = True
        if self.open_item is None:
            self.prose(number, raw, after)
            return
        self.no_markup(number, raw, f"clause {self.open_id()}")
        self.continuation(number, raw, indent)

    def fence_line(self, number: int, raw: str, indent: int) -> bool:
        """Handle a line that looks like a code fence; ``False`` if it is plain text."""
        if self.open_item is not None and (indent >= self.content or indent > 3):
            raise self.error(
                number,
                f"a code fence inside clause {self.open_id()}: a rule cannot hold a code block; "
                "end the clause (a blank line, then the fence unindented) or remove the fence",
            )
        fence = fence_open(raw, number)
        if fence is None:
            return False  # indented four or more outside a bullet: text, not a fence
        self.close()
        self.fence, self.closed = fence, False
        return True

    def comment_line(self, number: int, raw: str, indent: int) -> bool:
        """Handle an HTML comment line or the start of a comment block; else ``False``."""
        whole = is_comment_line(raw)
        if not whole and not opens_comment_block(raw):
            return False
        if self.inside(indent) or (not whole and self.open_item is not None and not self.blank):
            raise self.error(
                number,
                f"an HTML comment inside clause {self.open_id()}: it is not rendered, so the "
                "reviewer would not see the text it hides or splits; remove it, or put it on "
                "its own line after the clause",
            )
        if whole:
            self.after_comment = self.open_id() if self.open_item is not None else ""
            self.close()
            return True  # a one-line comment is never rendered, so never read as a rule
        self.close()
        self.comment, self.closed = number, False
        self.in_comment(number, raw.split("<!--", 1)[1])
        return True

    def in_comment(self, number: int, raw: str) -> None:
        text, end, rest = raw.partition("-->")
        if _STRAY_HEAD.search(text):
            raise self.error(
                number,
                f"a rule inside an HTML comment (opened at line {self.comment}): it is not "
                "rendered, so a reviewer cannot see it; delete it or take it out of the comment",
            )
        if not end:
            return
        if rest.strip():
            raise self.error(
                number,
                "text after '-->' on the line that ends an HTML comment; move it to a line"
                " of its own",
            )
        self.comment = 0

    def heading(self, number: int, raw: str, indent: int) -> None:
        if self.inside(indent):
            raise self.error(number, f"a heading inside clause {self.open_id()}")
        self.close()
        self.closed = False
        _check_prose(self.file, number, raw, "a heading", self.ids)

    def prose(self, number: int, raw: str, after_comment: str) -> None:
        if after_comment:
            raise self.error(
                number,
                f"text right after the HTML comment that ends clause {after_comment}: it is not "
                "part of the rule when rendered; put it in the rule's sentence or after a blank "
                "line",
            )
        if opens_inline_comment(raw):
            raise self.error(
                number,
                "an HTML comment that starts inside a line and runs past it; close it "
                "on the same line or put '<!--' at the start of a line",
            )
        where = (
            "text after a clause, after a blank line and not indented under its bullet"
            if self.closed
            else "outside any bullet"
        )
        _check_prose(self.file, number, raw, where, self.ids)
        self.closed = False

    def no_markup(self, number: int, raw: str, where: str) -> None:
        if (name := markup(raw)) is not None:
            raise self.error(
                number,
                f"{name} in {where}: rendered, it does not read as its text does, so it cannot "
                "be compiled as written; remove it",
            )

    def continuation(self, number: int, raw: str, indent: int) -> None:
        assert self.open_item is not None
        if self.blank and self.subs and _SUB_ITEM.match(raw) is None:
            raise self.error(
                number,
                "text after a blank line under a list; fold it into the clause or make it a clause",
            )
        self.blank = False
        sub = _SUB_ITEM.match(raw)
        if sub is not None and (not self.subs or indent == self.sub_indent):
            if not self.subs:
                _list_stem(self.file, *self.open_item)  # only a bare prohibition takes a list
                self.sub_indent = indent
            self.subs.append((number, [sub["body"]]))
        elif _NESTED_ITEM.match(raw):
            raise self.error(number, "nested list item; fold it into the clause")
        elif self.subs and indent > self.sub_indent:
            self.subs[-1][1].append(raw)  # a sub-bullet wrapped over several lines
        elif self.subs:
            raise self.error(number, "text after a list; make it a clause")
        else:
            self.open_item[2].append(raw)

    def finish(self) -> tuple[Clause, ...]:
        if self.fence is not None:
            raise self.error(
                self.fence.line,
                "a code fence that is never closed: everything after it renders as code; close it",
            )
        if self.comment:
            raise self.error(
                self.comment,
                "an HTML comment that is never closed: everything after it is "
                "hidden; close it with '-->'",
            )
        self.close()
        seen: set[str] = set()
        for clause in self.clauses:
            if clause.id in seen or clause.id in RESERVED_IDS:
                raise self.error(clause.line, f"duplicate or reserved id {clause.id!r}")
            seen.add(clause.id)
        return tuple(self.clauses)


def _check_prose(file: str, number: int, raw: str, where: str, ids: set[str]) -> None:
    """Text outside any rule: ignored, unless a person would read it as (part of) a rule."""
    if (word := _RULE_WORDS.search(raw)) is not None:
        raise ClauseError(
            f"{file}:{number}: this line reads as a rule ('{word.group()}') but is {where}, so "
            "it would be ignored. "
            "Make it a bullet ('- **<id>** — <sentence>'), indent it under the bullet it belongs "
            "to (at least as far as the bullet's text), or reword it so it states no rule."
        )
    if (subject := names_rule_subject(raw, ids)) is not None:
        raise ClauseError(
            f"{file}:{number}: text outside a rule that names '{subject}' ({where}): a reader "
            "may take it as part of a rule, but it would be ignored. Put it in the rule (or a "
            "new bullet), or reword it so it names no tier, operation or clause id."
        )


def split_clauses(markdown: str, file: str) -> tuple[Clause, ...]:
    """Return the clauses of ``markdown`` in order; ``file`` is recorded as provenance."""
    splitter = _Splitter(file)
    for number, raw in enumerate(markdown.splitlines(), start=1):
        splitter.line(number, raw)
    return splitter.finish()


def read_clauses(path: Path, root: Path) -> tuple[Clause, ...]:
    """Split the runbook at ``path``; provenance ``file`` is the POSIX path relative to ``root``."""
    file = path.resolve().relative_to(root.resolve()).as_posix()
    return split_clauses(path.read_text(encoding="utf-8"), file)
