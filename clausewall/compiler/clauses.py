"""Split a plain-English runbook into clauses, each with provenance.

Format (docs/CONTRACTS.md section 9): one clause per top-level bullet ``- **<id>** — <sentence>``,
inside the runbook's rules section.

The rules section. A runbook is documentation: numbered procedures, notes, tables, code. Rules are
read only inside a section the author marks, either a heading "Rules" or "Clausewall rules" (any
level, any case; it runs to the next heading of the same or a higher level) or the lines between
``<!-- clausewall:rules -->`` and ``<!-- clausewall:end -->`` (or the end of the file). Outside it,
text is ignored, except what a reader would take for a rule: a rule-shaped bullet or bold id
(``**X1** —``), or a line with a rule word ("may", "must", "never" ...) that names an agent, a tier,
an operation or a clause id. Those are refused ("a rule outside the rules section"), never skipped.
A runbook with no marker is all rules section, read as strictly as below (the format before the
marker existed, so existing runbooks and their signed line numbers are unchanged). A heading that
only resembles one ("Rules for agents", "Agent rules", "Policy", "Guardrails": "## Policy" may be
prose) does not mark it: when such a runbook is refused, the first problem says to rename it.

Inside the rules section, a bullet may wrap over several lines (indented or not); it ends at a
heading, a thematic break, the next top-level bullet, or a blank line followed by a line that is
not indented under it. As in CommonMark, a line indented under the bullet (at least as far as its
text, tabs to stops of four) after a blank line is a further paragraph of the same item: it is
joined to the sentence, which must then parse or is refused, so "No agent may deploy.\n\n  Unless
two engineers approved ..." is never read as the first sentence alone. Headings, prose, HTML
comments (never rendered) and code (fenced, or indented four columns) are ignored, except where
ignoring them would make the compiled rules differ from what a reviewer sees rendered
(``markdown_blocks.py`` holds the CommonMark rules used):
- a prose line or heading that reads as a rule ("may", "must", "never", "unless", "forbidden",
  "exempt", ...), or that names a tier ("staging", "prod" ...), an operation ("delete",
  "deploying" ...) or the id of a clause given above it ("R1 also covers ..."), a table row
  included, and in a marked rules section a line holding a verb of the policy set's vocabulary
  ("Truncate is fine."): a person reads it as part of a rule, so it is refused, never skipped.
  Raw HTML (``<div hidden>``, ``<details>``) in the rules section is refused: what it renders or
  hides is not its text. ``#word``
  without a space is text, not a heading (so under a bullet it is part of the sentence);
- a code fence (``` or ~~~) is closed only by the same character at least as long; a fence never
  closed, or a fence or indented code block inside a clause, is refused. A bullet inside code is
  an example the reader sees as code, never a rule;
- an HTML comment or tag, or strikethrough (``~~``), inside a clause is refused, as is a rule
  bullet inside any comment (one line or several), a comment never closed, text after ``-->`` on
  its line, and text right after a one-line comment that ends a clause (it is not part of the rule
  when rendered). A one-line comment on its own line after a clause is skipped (``clausewall
  suggest`` keeps the original sentence in one);
- a line is split only where CommonMark ends one (``\\n``, ``\\r\\n``, ``\\r``); any other control,
  separator, zero-width or bidi character anywhere in the file is refused.

Errors, not guesses (``ClauseError``, with ``file:line``; every problem in the file is reported in
one error, one line each, in line order):
- a top-level list item without a bold id and an em dash (``—``) separator;
- an empty sentence, a duplicate id, or the reserved id ``baseline``;
- a ``**<id>** —`` head anywhere but at the start of a top-level bullet (a "•" bullet, an
  indented item, a heading): a person reads it as a rule, so skipping it would be a silent drop;
- text after a blank line under a sub-list, or under a bullet but indented less than its text
  (it cannot be attached to one sentence without a guess);
- a heading, heading underline or thematic break inside a clause;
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
    content_column,
    fence_closes,
    fence_open,
    heading_parts,
    hidden_characters,
    indent_of,
    is_comment_line,
    is_fence_like,
    is_heading,
    is_html_block,
    is_near_rules_heading,
    is_rules_heading,
    is_thematic_break,
    markup,
    names_rule_subject,
    opens_comment_block,
    opens_inline_comment,
    region_marker,
    setext_level,
    split_lines,
)

RESERVED_IDS = frozenset({"baseline"})  # the @clause value of baseline permits

_ITEM = re.compile(r"^(?:[-*+]|\d+[.)])[ \t]+(?P<body>.*)$")
_ANY_ITEM = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])(?:[ \t]+(?P<body>.*))?$")
_NESTED_ITEM = re.compile(r"^[ \t]+(?:[-*+]|\d+[.)])[ \t]")
_HEAD = re.compile(r"^\*\*(?P<id>[A-Za-z0-9][A-Za-z0-9_-]*)\*\*\s+—(?P<text>.*)$")
_STRAY_HEAD = re.compile(r"\*\*[A-Za-z0-9][A-Za-z0-9_-]*\*\*\s+—")
# what a reader takes for a rule's head: a bold id, then an em or en dash; or a bold id with a
# digit (P1, PAY-2), then a colon or hyphen. "**Owner**: alice" is a label, not a rule.
_RULE_SHAPED = re.compile(
    r"(?:\*\*|__)[A-Za-z0-9][A-Za-z0-9_-]*(?:\*\*|__)\s*[\u2014\u2013]"
    r"|(?:\*\*|__)(?=[A-Za-z_-]*\d)[A-Za-z0-9][A-Za-z0-9_-]*(?:\*\*|__)\s*[:-]"
)
_SUB_ITEM = re.compile(r"^(?P<indent>[ \t]+)(?:[-*+]|\d+[.)])[ \t]+(?P<body>.*)$")
_AGENT = re.compile(r"\bagents?\b", re.IGNORECASE)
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
_WHERE_RULES_GO = (
    "under a '## Rules' heading, or between '<!-- clausewall:rules -->' and "
    "'<!-- clausewall:end -->'"
)


class ClauseError(ValueError):
    """The runbook cannot be split without guessing; ``problems`` holds one line per problem."""

    def __init__(self, message: str, problems: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.problems = problems or (message,)


class _Refusal(Exception):  # noqa: N818 - internal; collected into one ClauseError
    """One problem at one line; collected, then reported with the others."""

    def __init__(self, line: int, message: str) -> None:
        super().__init__(message)
        self.line, self.message = line, message


@dataclass(frozen=True)
class Clause:
    id: str
    text: str  # whitespace-normalized sentence
    file: str
    line: int  # 1-based line of the bullet
    sha256: str  # of ``text`` (UTF-8)


def normalize(text: str) -> str:
    return " ".join(text.split())


def _make(line: int, body: str, more: list[str], file: str) -> Clause:
    head = _HEAD.match(body)
    if head is None:
        raise _Refusal(line, "bullet must start with '**<id>** — '")
    text = normalize(" ".join([head["text"], *more]))
    if not text:
        raise _Refusal(line, f"clause {head['id']} has an empty sentence")
    return Clause(head["id"], text, file, line, sha256_hex(text.encode("utf-8")))


def _list_stem(line: int, body: str, more: list[str]) -> tuple[str, str]:
    """(id, stem) of a parent a list of sub-bullets completes; else a ``_Refusal``."""
    parent = _make(line, body, more, "")
    stem = _LIST_STEM.match(parent.text)
    if stem is None or _CONDITION.search(parent.text):
        raise _Refusal(line, "nested list item; fold it into the clause")
    return parent.id, stem["stem"]


def _list_clauses(
    file: str, head: tuple[str, str], subs: list[tuple[int, list[str]]]
) -> list[Clause]:
    clause_id, stem = head
    out = []
    for index, (line, parts) in enumerate(subs, start=1):
        item = re.sub(r"(?:[\s;,.]|\b(?:or|and)\b)+$", "", normalize(" ".join(parts)))
        if not item:
            raise _Refusal(line, "empty list item")
        text = f"{stem} {item}."
        out.append(Clause(f"{clause_id}-{index}", text, file, line, sha256_hex(text.encode())))
    return out


def _ids(clause_id: str) -> set[str]:
    """``clause_id`` and, for a clause split from a list (``P9-1``), its parent's id."""
    return {clause_id, clause_id.rsplit("-", 1)[0]} if "-" in clause_id else {clause_id}


class _Splitter:
    """One pass over the lines; every structure it cannot map 1:1 to a clause is a problem.

    ``regions``: rules are read only inside a marked rules section (``False``: the whole file is
    one, for a runbook that marks none).
    """

    def __init__(self, file: str, regions: bool, verbs: frozenset[str] = frozenset()) -> None:
        self.file = file
        self.regions = regions
        self.verbs = verbs  # the policy set's verbs and their forms (a marked section only)
        self.saw_marker = False
        self.region_level = 0  # level of the "## Rules" heading whose section is open (0: none)
        self.comment_region = 0  # line of an open "<!-- clausewall:rules -->" (0: none)
        self.problems: list[tuple[int, str]] = []
        self.clauses: list[Clause] = []
        self.ids: set[str] = set()  # clause ids given so far (prose naming one is refused)
        self.open_item: tuple[int, str, list[str]] | None = None  # (line, body, continuation)
        self.broken = False  # the open item is already refused: swallow its lines quietly
        self.subs: list[tuple[int, list[str]]] = []  # the open item's sub-bullets
        self.sub_indent = 0
        self.content = 0  # the column where the open item's text starts (CommonMark)
        self.blank = False  # a blank line since the open item's last line
        self.closed = False  # a clause was just closed by a blank line, only blanks since
        self.para = False  # the line before was paragraph text (a setext underline may follow)
        self.fence: Fence | None = None  # an open fenced code block
        self.code: int | None = None  # the indent of an open indented code block
        self.doc_content = 0  # outside the rules: where a documentation list item's text starts
        self.comment = 0  # line of an open multi-line HTML comment (0: none)
        self.after_comment = ""  # id of the clause a one-line comment just ended
        self.near_heading: tuple[int, str] | None = None  # "## Policy": not a rules heading

    @property
    def in_region(self) -> bool:
        return not self.regions or bool(self.region_level or self.comment_region)

    def fail(self, number: int, message: str) -> None:
        self.problems.append((number, message))

    def open_id(self) -> str:
        head = _HEAD.match(self.open_item[1]) if self.open_item else None
        return head["id"] if head else "?"

    def drop(self) -> None:
        """Forget the open item (it is refused already); its clause is not compiled."""
        self.open_item, self.broken, self.blank = None, False, False
        self.subs = []

    def close(self) -> None:
        item, self.open_item = self.open_item, None
        subs, self.subs = self.subs, []
        broken, self.broken, self.blank = self.broken, False, False
        if item is None or broken:
            return
        try:
            if subs:
                new = _list_clauses(self.file, _list_stem(*item), subs)
            else:
                new = [_make(*item, self.file)]
        except _Refusal as refusal:
            self.fail(refusal.line, refusal.message)
            return
        self.clauses.extend(new)
        for clause in new:
            self.ids |= _ids(clause.id)

    def inside(self, indent: int) -> bool:
        """A line at ``indent`` would belong to the open clause (CommonMark containment)."""
        return self.open_item is not None and indent >= self.content

    def line(self, number: int, raw: str) -> None:
        indent = indent_of(raw)
        if self.fence is not None:
            if not (self.fence.base and raw.strip() and indent < self.fence.base):
                if fence_closes(self.fence, raw):
                    self.fence = None
                return  # a line inside a fence is code, never a rule
            self.fence = None  # the list item holding the fence ended, and the fence with it
        if self.comment:
            self.in_comment(number, raw)
            return
        if self.code is not None:
            if not raw.strip() or indent >= self.code:
                return  # a line of an indented code block
            self.code = None
        try:
            self.block(number, raw, indent)
        except _Refusal as refusal:
            self.fail(refusal.line, refusal.message)
            self.broken = self.open_item is not None

    def block(self, number: int, raw: str, indent: int) -> None:
        para, self.para = self.para, False
        if not raw.strip():
            self.blank = self.blank or self.open_item is not None
            self.after_comment = ""
            return
        if self.doc_content and indent < self.doc_content and not para:
            self.doc_content = 0  # a documentation list item ends where its text is not indented
        if self.code_block(number, indent, para):
            return
        if is_fence_like(raw) and self.fence_line(number, raw, indent):
            return
        if self.comment_line(number, raw, indent):
            return
        after, self.after_comment = self.after_comment, ""
        if self.underline(number, raw, indent, para):
            return
        if is_heading(raw):
            self.heading(number, raw, indent)
            return
        self.para = True
        if self.in_region:
            self.rule_text(number, raw, indent, after)
        else:
            self.doc_text(number, raw, after)

    def code_block(self, number: int, indent: int, para: bool) -> bool:
        """An indented code block starts here (it cannot interrupt a paragraph)."""
        if para:
            return False
        if self.open_item is not None:
            if not (self.blank and indent >= self.content + 4):
                return False
            self.fail(
                number,
                f"a code block (indented four columns past the bullet's text) inside clause "
                f"{self.open_id()}: a rule cannot hold code; end the clause or remove the code",
            )
            self.code = self.content + 4
            self.drop()
            return True
        base = 0 if self.in_region else self.doc_content
        if indent < base + 4:
            return False
        self.code = base + 4
        return True

    def fence_line(self, number: int, raw: str, indent: int) -> bool:
        """Handle a line that looks like a code fence; ``False`` if it is plain text."""
        if self.open_item is not None and (indent >= self.content or indent > 3):
            self.fail(
                number,
                f"a code fence inside clause {self.open_id()}: a rule cannot hold a code block; "
                "end the clause (a blank line, then the fence unindented) or remove the fence",
            )
            base = self.content if indent >= self.content else 0
            self.drop()
            self.fence = fence_open(raw, number, base)
            return True
        if self.doc_content and indent < self.doc_content:
            self.doc_content = 0
        fence = fence_open(raw, number, 0 if self.in_region else self.doc_content)
        if fence is None:
            return False  # indented four or more outside a bullet, or "```a`b": text
        self.close()
        self.fence, self.closed = fence, False
        return True

    def comment_line(self, number: int, raw: str, indent: int) -> bool:
        """Handle an HTML comment line or the start of a comment block; else ``False``."""
        whole = is_comment_line(raw)
        if not whole and not opens_comment_block(raw):
            return False
        if self.inside(indent) or (not whole and self.open_item is not None and not self.blank):
            self.fail(
                number,
                f"an HTML comment inside clause {self.open_id()}: it is not rendered, so the "
                "reviewer would not see the text it hides or splits; remove it, or put it on "
                "its own line after the clause",
            )
            self.drop()
        elif whole:
            self.after_comment = self.open_id() if self.open_item is not None else ""
            self.close()
        else:
            self.close()
        if whole:
            self.in_comment(number, raw, opened=number)
            if (kind := region_marker(raw)) is not None:
                self.marker(number, kind)
            return True  # a one-line comment is never rendered, so never read as a rule
        self.comment, self.closed = number, False
        self.in_comment(number, raw.split("<!--", 1)[1])
        return True

    def marker(self, number: int, kind: str) -> None:
        if not self.regions:
            return
        self.saw_marker = True
        if kind == "end":
            if not self.comment_region:
                self.fail(number, "'<!-- clausewall:end -->' without '<!-- clausewall:rules -->'")
            self.comment_region = 0
        elif self.in_region:
            self.fail(number, "'<!-- clausewall:rules -->' inside the rules section already open")
        else:
            self.comment_region, self.doc_content = number, 0

    def in_comment(self, number: int, raw: str, opened: int = 0) -> None:
        text, end, rest = raw.partition("-->")
        if _RULE_SHAPED.search(text):
            self.fail(
                number,
                f"a rule inside an HTML comment (opened at line {opened or self.comment}): it is "
                "not rendered, so a reviewer cannot see it; delete it or take it out of the "
                "comment",
            )
        if opened or not end:
            return
        if rest.strip():
            self.fail(
                number,
                "text after '-->' on the line that ends an HTML comment; move it to a line"
                " of its own",
            )
        self.comment = 0

    def underline(self, number: int, raw: str, indent: int, para: bool) -> bool:
        """A setext heading underline or a thematic break; ``False`` if ``raw`` is neither."""
        in_item = self.inside(indent)
        level = setext_level(raw) if indent <= 3 or in_item else 0
        if level and para and (self.open_item is None or in_item):
            if in_item:
                self.fail(
                    number,
                    f"a heading underline inside clause {self.open_id()}: rendered, the "
                    "clause's text becomes a heading; remove it or end the clause first",
                )
                self.drop()
                return True
            self.end_region(level)  # the paragraph above is a heading (it was checked as text)
            self.closed = False
            return True
        if not is_thematic_break(raw) or not (indent <= 3 or in_item):
            return False
        if in_item:
            self.fail(number, f"a thematic break inside clause {self.open_id()}; remove it")
            self.drop()
            return True
        self.close()  # a break ends the clause: the next line is not part of its sentence
        self.closed = False
        return True

    def end_region(self, level: int) -> None:
        if self.regions and self.region_level and level <= self.region_level:
            self.close()
            self.region_level = 0

    def heading(self, number: int, raw: str, indent: int) -> None:
        if self.inside(indent):
            self.fail(number, f"a heading inside clause {self.open_id()}")
            self.drop()
            return
        self.close()
        self.closed, self.doc_content = False, 0
        level, text = heading_parts(raw)
        self.end_region(level)
        if self.near_heading is None and is_near_rules_heading(text):
            self.near_heading = (number, " ".join(text.split()))
        if self.regions and not self.in_region and is_rules_heading(text):
            self.saw_marker, self.region_level = True, level
        elif self.in_region and _STRAY_HEAD.search(raw):
            self.fail(number, "clause-like '**<id>** —' outside a top-level bullet")
        elif self.in_region:
            self.check_prose(number, raw, "a heading")
        else:
            self.check_doc(number, raw)

    def rule_text(self, number: int, raw: str, indent: int, after: str) -> None:
        if _STRAY_HEAD.search(raw) and not _ITEM.match(raw):
            # "• **P1** — ...", an indented "    - **P1** — ..." or a heading: it reads as a rule
            # to a person but is not a top-level bullet, so it would be skipped without a word.
            raise _Refusal(number, "clause-like '**<id>** —' outside a top-level bullet")
        if item := _ITEM.match(raw):
            self.close()
            self.open_item = (number, item["body"], [])
            self.content = content_column(raw, item.start("body"))
            self.closed = False
            self.broken = not self.no_markup(number, item["body"], "this clause")
            return
        if self.open_item is not None and self.blank and indent < self.content:
            # after a blank line, a line not indented under the bullet ends it (CommonMark)
            self.close()
            self.closed = True
        if self.open_item is None and is_html_block(raw):
            raise _Refusal(
                number,
                "raw HTML in the rules section (such as <div hidden> or <details>): what it "
                "renders or hides is not what its text says, so the reviewer and the compiler "
                "would not read the same rules; remove it, or move it out of the rules section",
            )
        if self.open_item is None:
            self.prose(number, raw, after)
        elif not self.broken:
            self.broken = not self.no_markup(number, raw, f"clause {self.open_id()}")
            self.continuation(number, raw, indent)

    def doc_text(self, number: int, raw: str, after: str) -> None:
        """A line of documentation outside the rules section."""
        if item := _ANY_ITEM.match(raw):
            body = item.start("body") if item["body"] is not None else len(raw)
            self.doc_content = content_column(raw, body)
        self.comment_checks(number, raw, after)
        self.check_doc(number, raw)

    def check_doc(self, number: int, raw: str) -> None:
        if _RULE_SHAPED.search(raw):
            self.fail(
                number,
                f"a rule outside the rules section: it would be ignored. Put it {_WHERE_RULES_GO}"
                ", or drop the bold id if it is not a rule",
            )
            return
        word = _RULE_WORDS.search(raw)
        agent = _AGENT.search(raw)
        subject = agent.group() if agent else names_rule_subject(raw, self.ids)
        if word is not None and subject is not None:
            self.fail(
                number,
                f"this line reads as a rule ('{word.group()}' ... '{subject}') but is outside "
                f"the rules section, so it would be ignored. Make it a bullet {_WHERE_RULES_GO}, "
                "or reword it so it states no rule",
            )

    def comment_checks(self, number: int, raw: str, after_comment: str) -> None:
        if after_comment:
            self.fail(
                number,
                f"text right after the HTML comment that ends clause {after_comment}: it is not "
                "part of the rule when rendered; put it in the rule's sentence or after a blank "
                "line",
            )
        if opens_inline_comment(raw):
            self.fail(
                number,
                "an HTML comment that starts inside a line and runs past it; close it "
                "on the same line or put '<!--' at the start of a line",
            )

    def prose(self, number: int, raw: str, after_comment: str) -> None:
        self.comment_checks(number, raw, after_comment)
        where = (
            "text after a clause, after a blank line and not indented under its bullet"
            if self.closed
            else "outside any bullet"
        )
        self.check_prose(number, raw, where)
        self.closed = False

    def check_prose(self, number: int, raw: str, where: str) -> None:
        """Text in the rules section outside any rule: ignored, unless it reads as (part of) one."""
        if (word := _RULE_WORDS.search(raw)) is not None:
            self.fail(
                number,
                f"this line reads as a rule ('{word.group()}') but is {where}, so it would be "
                "ignored. Make it a bullet ('- **<id>** — <sentence>'), indent it under the "
                "bullet it belongs to (at least as far as the bullet's text), or reword it so it "
                "states no rule.",
            )
        elif (subject := names_rule_subject(raw, self.ids) or self.catalog_verb(raw)) is not None:
            self.fail(
                number,
                f"text outside a rule that names '{subject}' ({where}): a reader may take it as "
                "part of a rule, but it would be ignored. Put it in the rule (or a new bullet), "
                "or reword it so it names no tier, operation or clause id.",
            )

    def catalog_verb(self, raw: str) -> str | None:
        """In a marked rules section, a verb of the policy set's vocabulary ("Truncate is
        fine."): a line that names an operation the catalog has reads as part of a rule."""
        if not self.regions:
            return None
        for match in re.finditer(r"[A-Za-z]+", raw):
            if match.group().lower() in self.verbs:
                return match.group()
        return None

    def no_markup(self, number: int, raw: str, where: str) -> bool:
        if (name := markup(raw)) is not None:
            self.fail(
                number,
                f"{name} in {where}: rendered, it does not read as its text does, so it cannot "
                "be compiled as written; remove it",
            )
            return False
        return True

    def continuation(self, number: int, raw: str, indent: int) -> None:
        if self.open_item is None:
            return
        if self.blank and self.subs and _SUB_ITEM.match(raw) is None:
            raise _Refusal(
                number,
                "text after a blank line under a list; fold it into the clause or make it a clause",
            )
        self.blank = False
        sub = _SUB_ITEM.match(raw)
        if sub is not None and (not self.subs or indent == self.sub_indent):
            if not self.subs:
                _list_stem(*self.open_item)  # only a bare prohibition takes a list
                self.sub_indent = indent
            self.subs.append((number, [sub["body"]]))
        elif _NESTED_ITEM.match(raw):
            raise _Refusal(number, "nested list item; fold it into the clause")
        elif self.subs and indent > self.sub_indent:
            self.subs[-1][1].append(raw)  # a sub-bullet wrapped over several lines
        elif self.subs:
            raise _Refusal(number, "text after a list; make it a clause")
        else:
            self.open_item[2].append(raw)

    def finish(self) -> None:
        if self.fence is not None:
            self.fail(
                self.fence.line,
                "a code fence that is never closed: everything after it renders as code; close it",
            )
        if self.comment:
            self.fail(
                self.comment,
                "an HTML comment that is never closed: everything after it is "
                "hidden; close it with '-->'",
            )
        self.close()
        seen: set[str] = set()
        for clause in self.clauses:
            if clause.id in seen or clause.id in RESERVED_IDS:
                self.fail(clause.line, f"duplicate or reserved id {clause.id!r}")
            seen.add(clause.id)


def _split(
    lines: list[str], file: str, regions: bool, verbs: frozenset[str] = frozenset()
) -> _Splitter:
    splitter = _Splitter(file, regions, verbs)
    for number, raw in enumerate(lines, start=1):
        splitter.line(number, raw)
    splitter.finish()
    return splitter


def _hidden(lines: list[str]) -> list[tuple[int, str]]:
    found = []
    for number, raw in enumerate(lines, start=1):
        if codes := hidden_characters(raw):
            found.append(
                (
                    number,
                    f"{', '.join(dict.fromkeys(codes))} in this line: a control, separator, "
                    "zero-width or bidi character renders as nothing (or reorders or breaks the "
                    "text), so the reviewer and the compiler would not read the same words; "
                    "remove it",
                )
            )
    return found


def _rename(heading: tuple[int, str]) -> str:
    """The note on the first problem of a runbook whose rules heading is not one."""
    number, text = heading
    return (
        f" (no rules section is marked, so the whole file is read as rules; the heading "
        f"'{text}' at line {number} does not mark one: rename it '## Rules', or put the rules "
        "between '<!-- clausewall:rules -->' and '<!-- clausewall:end -->', and the "
        "documentation outside them is then ignored)"
    )


def split_clauses(
    markdown: str, file: str, verbs: frozenset[str] = frozenset()
) -> tuple[Clause, ...]:
    """Return the clauses of ``markdown`` in order; ``file`` is recorded as provenance.

    ``verbs``: the policy set's verbs and their forms (lowercase); a line outside any bullet in
    a marked rules section that holds one is refused, as a line naming a tier is.
    Every problem found is reported in one ``ClauseError``, a ``file:line: message`` line each.
    """
    lines = split_lines(markdown)
    splitter = _split(lines, file, regions=True, verbs=verbs)
    if not splitter.saw_marker:
        splitter = _split(lines, file, regions=False)  # no rules section marked: all of it is
    found = dict.fromkeys(_hidden(lines) + splitter.problems)  # in order, each once
    problems = sorted(found, key=lambda problem: problem[0])
    if problems and not splitter.regions and splitter.near_heading is not None:
        problems[0] = (problems[0][0], f"{problems[0][1]}{_rename(splitter.near_heading)}")
    if problems:
        lines_out = tuple(f"{file}:{number}: {message}" for number, message in problems)
        raise ClauseError("\n".join(lines_out), lines_out)
    return tuple(splitter.clauses)


def read_clauses(path: Path, root: Path, verbs: frozenset[str] = frozenset()) -> tuple[Clause, ...]:
    """Split the runbook at ``path``; provenance ``file`` is the POSIX path relative to ``root``."""
    file = path.resolve().relative_to(root.resolve()).as_posix()
    return split_clauses(path.read_text(encoding="utf-8"), file, verbs)
