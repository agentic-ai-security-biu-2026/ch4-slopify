"""The line-by-line pass over a runbook that finds its rules (format: ``clauses.py``).

Every structure that cannot be mapped one to one to a clause is a problem, never a guess, and a
line the reviewer would take for a rule, or for part of one, is never skipped without a word:
``ignored`` holds the prose of the rules section that belongs to no rule and is not enforced.
"""

import re

from clausewall.compiler.clause_text import (
    ACTOR,
    AGENT,
    ANY_ITEM,
    FORBIDS,
    GENERIC_VERBS,
    HEAD,
    ITEM,
    NESTED_ITEM,
    NOTE_TO_SELF,
    PLACE_OR_TOOL,
    RESERVED_IDS,
    RULE_SHAPED,
    RULE_WORDS,
    STRAY_HEAD,
    SUB_ITEM,
    TOOL_NOTE,
    WAIVES,
    Clause,
    LineRefusal,
    ids,
    list_clauses,
    list_stem,
    make,
)
from clausewall.compiler.lookalikes import lookalike_head, lookalike_reference
from clausewall.compiler.markdown_blocks import (
    Fence,
    content_column,
    fence_closes,
    fence_open,
    heading_parts,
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
)

_WHERE_RULES_GO = (
    "under a '## Rules' heading, or between '<!-- clausewall:rules -->' and "
    "'<!-- clausewall:end -->'"
)


class Splitter:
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
        self.ignored: list[tuple[int, str]] = []  # paragraphs of prose, by their first line
        self.documentation: list[tuple[int, str]] = []  # paragraphs outside the rules section
        self.doc_line = 0  # the line of the last documentation text
        self.prose_line = 0  # the line of the last ignored prose (a paragraph goes on after it)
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
        self.hidden: list[tuple[int, str]] = []  # the text lines of the comment being read
        self.shown: list[tuple[int, str]] = []  # every line that is not code, for its ids
        self.after_comment = ""  # id of the clause a one-line comment just ended
        self.near_heading: tuple[int, str] | None = None  # "## Policy": not a rules heading

    @property
    def in_region(self) -> bool:
        return not self.regions or bool(self.region_level or self.comment_region)

    def fail(self, number: int, message: str) -> None:
        self.problems.append((number, message))

    def open_id(self) -> str:
        head = HEAD.match(self.open_item[1]) if self.open_item else None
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
                new = list_clauses(self.file, list_stem(*item), subs)
            else:
                new = [make(*item, self.file)]
        except LineRefusal as refusal:
            self.fail(refusal.line, refusal.message)
            return
        self.clauses.extend(new)
        for clause in new:
            self.ids |= ids(clause.id)

    def inside(self, indent: int) -> bool:
        """A line at ``indent`` would belong to the open clause (CommonMark containment)."""
        return self.open_item is not None and indent >= self.content

    def line(self, number: int, raw: str) -> None:
        indent = indent_of(raw)
        if self.fence is not None:
            if not (self.fence.base and raw.strip() and indent < self.fence.base):
                if fence_closes(self.fence, raw):
                    self.fence = None
                elif (self.in_region or not self.regions) and RULE_SHAPED.search(raw):
                    self.ignored.append((number, " ".join(raw.split())))
                return  # a line inside a fence is code, never a rule; the author is told
            self.fence = None  # the list item holding the fence ended, and the fence with it
        if self.comment:
            self.shown.append((number, raw))
            self.in_comment(number, raw)
            return
        if self.code is not None:
            if not raw.strip() or indent >= self.code:
                return  # a line of an indented code block
            self.code = None
        self.shown.append((number, raw))
        try:
            self.block(number, raw, indent)
        except LineRefusal as refusal:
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
            self.shown.pop()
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
        self.shown.pop()  # code shows an id, it does not name a rule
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
            kind = region_marker(raw)
            if kind is None or not self.regions:
                said = raw.strip().removeprefix("<!--").removesuffix("-->")
                self.in_comment(number, f"{said}-->", opened=number)
            if kind is not None:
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
        if RULE_SHAPED.search(text):
            self.fail(
                number,
                f"a rule inside an HTML comment (opened at line {opened or self.comment}): it is "
                "not rendered, so a reviewer cannot see it; delete it or take it out of the "
                "comment",
            )
            self.hidden = []
        elif text.strip():
            self.hidden.append((number, text))
        if end or not text.strip():
            self.check_hidden()  # a blank line ends a paragraph, as it does in the text
        if opened or not end:
            return
        if rest.strip():
            self.fail(
                number,
                "text after '-->' on the line that ends an HTML comment; move it to a line"
                " of its own",
            )
        self.comment = 0

    def check_hidden(self) -> None:
        """A paragraph of an HTML comment, read as the same words outside it are: what reads as a
        rule or waives one stops the build, and in the rules section anything but a note to self
        is reported, since the author may take it for part of the rules."""
        lines, self.hidden = self.hidden, []
        if not lines:
            return
        number, text = lines[0][0], " ".join(" ".join(line for _, line in lines).split())
        word = RULE_WORDS.search(text)
        agent = AGENT.search(text)
        subject = agent.group() if agent else names_rule_subject(text, self.ids)
        if RULE_SHAPED.search(text) or (word and (self.in_region or subject)):
            said = word.group() if word else "a bold rule id"
            self.fail(
                number,
                f"this HTML comment reads as a rule ('{said}'), but a comment is not rendered "
                "and never enforced. Make it a bullet "
                f"{'' if self.in_region else _WHERE_RULES_GO + ' '}('- **<id>** — <sentence>'), "
                "or delete it or reword it so it states no rule",
            )
            return
        if self.in_region and NOTE_TO_SELF.match(text) is None:
            self.ignored.append((number, f"<!-- {text} -->"))
        else:  # reported only if it says something of a rule (``unenforced``)
            note = TOOL_NOTE.sub("", text, count=1) if TOOL_NOTE.match(text) else text
            self.documentation.append((number, f"<!-- {note.strip()} -->"))
            self.doc_line = 0  # the next paragraph of documentation is one of its own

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
        elif self.in_region and STRAY_HEAD.search(raw):
            self.fail(number, "clause-like '**<id>** —' outside a top-level bullet")
        elif self.in_region:
            if self.check_prose(number, raw, "a heading"):
                self.documentation.append((number, " ".join(raw.split())))
                self.doc_line = 0
        else:
            self.check_doc(number, raw)

    def rule_text(self, number: int, raw: str, indent: int, after: str) -> None:
        if STRAY_HEAD.search(raw) and not ITEM.match(raw):
            # "• **P1** — ...", an indented "    - **P1** — ..." or a heading: it reads as a rule
            # to a person but is not a top-level bullet, so it would be skipped without a word.
            raise LineRefusal(number, "clause-like '**<id>** —' outside a top-level bullet")
        if item := ITEM.match(raw):
            self.close()
            if lookalike_head(item["body"]):  # ``check_ids`` names the letter
                self.closed = False
                return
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
            raise LineRefusal(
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
        if item := ANY_ITEM.match(raw):
            body = item.start("body") if item["body"] is not None else len(raw)
            self.doc_content = content_column(raw, body)
        self.comment_checks(number, raw, after)
        self.check_doc(number, raw)

    def check_doc(self, number: int, raw: str) -> None:
        if RULE_SHAPED.search(raw):
            self.fail(
                number,
                f"a rule outside the rules section: it would be ignored. Put it {_WHERE_RULES_GO}"
                ", or drop the bold id if it is not a rule",
            )
            return
        word = RULE_WORDS.search(raw)
        agent = AGENT.search(raw)
        subject = agent.group() if agent else names_rule_subject(raw, self.ids)
        if word is not None and subject is not None:
            self.fail(
                number,
                f"this line reads as a rule ('{word.group()}' ... '{subject}') but is outside "
                f"the rules section, so it would be ignored. Make it a bullet {_WHERE_RULES_GO}, "
                "or reword it so it states no rule",
            )
            return
        goes_on = self.doc_line == number - 1 and not (ANY_ITEM.match(raw) or is_heading(raw))
        text = " ".join(raw.split())
        if goes_on and self.documentation:
            first, said = self.documentation.pop()
            self.documentation.append((first, f"{said} {text}"))
        else:
            self.documentation.append((number, text))
        self.doc_line = number

    def unenforced(self) -> None:
        """Text in no rule, once every clause id is known: text that names a rule and sets it
        aside ("P2 is waived for ...") is refused; text that names one, sets rules aside or
        forbids something is added to ``ignored``, wherever it stands. The introduction of a
        runbook that marks no section is reported only if it says one of these."""
        start = self.clauses[0].line if self.clauses and not self.regions else 0
        kept = []
        for number, text in sorted([*self.ignored, *self.documentation]):
            named = next((i for i in sorted(self.ids) if self.names(i, text)), None)
            waives = WAIVES.search(text)
            if named is not None and waives is not None:
                self.fail(
                    number,
                    f"this text names rule '{named}' and says '{waives.group()}', but it is in no "
                    f"rule, so '{named}' would still hold as written. Change the rule's own "
                    "bullet, or remove this text",
                )
                continue
            forbids = FORBIDS.search(text) and (
                AGENT.search(text) or names_rule_subject(text, set())
            )
            documentation = (number, text) in self.documentation
            policy = forbids or self.may_be_policy(text)
            if named or waives or policy or not (documentation or number < start):
                kept.append((number, text))
        self.ignored = kept

    def may_be_policy(self, text: str) -> bool:
        """A sentence that names someone a rule may bind and a place, a tool or an operation:
        told apart by what it is about, not by how it forbids."""
        for sentence in re.split(r"(?<=[.!?;])\s+", text):
            if ACTOR.search(sentence) is None:
                continue
            if names_rule_subject(sentence, set()) or PLACE_OR_TOOL.search(sentence):
                return True
            words = (w.lower() for w in re.findall(r"[A-Za-z]+", sentence))
            if any(w in self.verbs and not GENERIC_VERBS.fullmatch(w) for w in words):
                return True
        return False

    def check_ids(self) -> None:
        """Ids spelt with letters that only look like ASCII: each is an error, with the letter."""
        for number, raw in self.shown:
            if found := lookalike_head(raw) or lookalike_reference(raw, self.ids):
                self.fail(number, found)

    @staticmethod
    def names(clause_id: str, text: str) -> bool:
        """A one-letter id ("A") is no name in prose: it is most often the article."""
        pattern = rf"(?<![\w-]){re.escape(clause_id)}(?![\w-])"
        return len(clause_id) > 1 and re.search(pattern, text) is not None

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
        if self.check_prose(number, raw, where):
            self.ignore(number, raw)
        self.closed = False

    def ignore(self, number: int, raw: str) -> None:
        """Record prose no rule holds; the lines of one paragraph are one entry."""
        text = " ".join(raw.split())
        if self.ignored and self.prose_line == number - 1:
            first, said = self.ignored.pop()
            number_of, text = first, f"{said} {text}"
        else:
            number_of = number
        self.ignored.append((number_of, text))
        self.prose_line = number

    def check_prose(self, number: int, raw: str, where: str) -> bool:
        """Text in the rules section outside any rule: refused if it reads as (part of) one,
        else ignored (``True``)."""
        if (word := RULE_WORDS.search(raw)) is not None:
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
        else:
            return True
        return False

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
        if self.blank and self.subs and SUB_ITEM.match(raw) is None:
            raise LineRefusal(
                number,
                "text after a blank line under a list; fold it into the clause or make it a clause",
            )
        self.blank = False
        sub = SUB_ITEM.match(raw)
        if sub is not None and (not self.subs or indent == self.sub_indent):
            if not self.subs:
                list_stem(*self.open_item)  # only a bare prohibition takes a list
                self.sub_indent = indent
            self.subs.append((number, [sub["body"]]))
        elif NESTED_ITEM.match(raw):
            raise LineRefusal(number, "nested list item; fold it into the clause")
        elif self.subs and indent > self.sub_indent:
            self.subs[-1][1].append(raw)  # a sub-bullet wrapped over several lines
        elif self.subs:
            raise LineRefusal(number, "text after a list; make it a clause")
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
        self.check_ids()
        self.unenforced()
