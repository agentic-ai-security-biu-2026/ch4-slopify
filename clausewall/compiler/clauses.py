"""Split a plain-English runbook into clauses, each with provenance.

Format (docs/CONTRACTS.md section 9): one clause per top-level bullet ``- **<id>** — <sentence>``,
inside the runbook's rules section.

The rules section is a heading "Rules" or "Clausewall rules" (any level, any case; it runs to the
next heading of the same or a higher level) or the lines between ``<!-- clausewall:rules -->`` and
``<!-- clausewall:end -->`` (or the end of the file). Outside it, text is documentation and is
ignored, except what a reader would take for a rule (a rule-shaped bullet or bold id, or a line
with a rule word that names an agent, a tier, an operation or a clause id), and text that names a
clause and sets it aside ("P2 is waived"): that is refused. Text outside a rule that only names a
clause, speaks of waiving or lifting, forbids something ("Nobody touches prod on Fridays"), or has
a sentence that names both someone (an agent, an engineer, anyone) and a tier, an environment, a
tool or an operation ("Agents stay off prod at lunch") is listed in ``Split.ignored``, so the
author is told it is not enforced. A runbook with no marker is
all rules section. A heading that only resembles one ("Rules for agents", "Policy") does not mark
it: when such a runbook is refused, the first problem says to rename it.

Inside the rules section a bullet may wrap over several lines, and a line indented under it after
a blank line is a further paragraph of the same item (CommonMark; ``markdown_blocks.py``), so "No
agent may deploy.\\n\\n  Unless two engineers approved ..." is never read as the first sentence
alone. What is refused there, because rendering it and compiling it would not say the same:
- a prose line or heading that reads as a rule, or that names a tier, an operation or a clause id
  (any other prose is ignored, and listed in ``Split.ignored`` so the author is told);
- raw HTML, strikethrough, and a comment, code block, heading or thematic break inside a clause;
- a rule inside a comment or a comment or code fence never closed;
- a list item without a bold id and an em dash, an empty sentence, a duplicate or reserved id;
- a nested list item (it may be a qualifier or an exception), except a list that completes a bare
  prohibition (``clause_text.py``);
- control, separator, zero-width and bidi characters, anywhere in the file;
- a rule id in letters that only look like ASCII, anywhere but in code (``lookalikes.py``).

An HTML comment is read as the same words outside it are: one that reads as a rule or waives one
is refused, and any other in the rules section is listed in ``Split.ignored``, except a note to
self ("TODO: spellcheck") that says nothing of a rule.

Every problem is reported in one ``ClauseError``, a ``file:line: message`` line each, in order.
"""

from typing import NamedTuple

from clausewall.compiler.clause_text import Clause, ClauseError
from clausewall.compiler.markdown_blocks import hidden_characters, split_lines
from clausewall.compiler.splitter import Splitter

__all__ = ["Clause", "ClauseError", "Split", "split_clauses", "split_runbook"]


class Split(NamedTuple):
    clauses: tuple[Clause, ...]
    ignored: tuple[tuple[int, str], ...]  # (line, text) of prose no rule holds


def _split(
    lines: list[str], file: str, regions: bool, verbs: frozenset[str] = frozenset()
) -> Splitter:
    splitter = Splitter(file, regions, verbs)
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
    """The clauses of ``markdown`` in order (``split_runbook``, without the ignored prose)."""
    return split_runbook(markdown, file, verbs).clauses


def split_runbook(markdown: str, file: str, verbs: frozenset[str] = frozenset()) -> Split:
    """The clauses of ``markdown`` in order, and the prose of its rules section that no rule
    holds; ``file`` is recorded as provenance.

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
    return Split(tuple(splitter.clauses), tuple(splitter.ignored))
