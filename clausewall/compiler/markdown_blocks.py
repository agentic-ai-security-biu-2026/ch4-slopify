"""The few CommonMark block rules the runbook splitter needs (``clauses.py``), and nothing more.

The splitter's promise is that what a reviewer sees in rendered Markdown is what compiles. These
helpers recognise the structures that would break that promise if read line by line: fenced code
(backtick or tilde fences, closed only by the same character at least as long, CommonMark 4.5),
ATX headings (``#`` then a space, so ``#incidents`` is text, 4.2), HTML comments (one line, or a
block that runs to the line holding ``-->``, 4.6), and inline markup a clause must not hold
(HTML, strikethrough). They also say whether text outside a rule names something a rule would:
a tier, an operation, or a clause id given earlier.
"""

import re
from dataclasses import dataclass

from clausewall.compiler.lexicon import LEXICON


@dataclass(frozen=True)
class Fence:
    char: str  # "`" or "~"
    length: int  # at least 3
    line: int  # 1-based line of the opening fence


_FENCE = re.compile(r"^(?P<indent> {0,3})(?P<run>`{3,}|~{3,})(?P<info>.*)$")
_FENCE_LIKE = re.compile(r"^\s*(?:`{3,}|~{3,})")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_COMMENT_LINE = re.compile(r"\s*<!--(?:(?!-->).)*-->\s*")
_COMMENT_START = re.compile(r"^ {0,3}<!--")
# markup that renders differently from its text: HTML (a comment or a tag) and strikethrough
_MARKUP = (
    (re.compile(r"<!--|-->"), "an HTML comment"),
    (re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>"), "an HTML tag"),
    (re.compile(r"~~"), "strikethrough (~~)"),
)
_TIER_WORDS = re.compile(
    r"\b(?:"
    + "|".join(
        sorted(
            (re.escape(p) for ps in LEXICON.raw["tiers"].values() for p in ps),
            key=len,
            reverse=True,
        )
    )
    + r")\b",
    re.IGNORECASE,
)
# operations the runbooks' rules govern; a fixed list, since the splitter reads no vocabulary
_ACTION_WORDS = re.compile(
    r"\b(?:delet(?:e|es|ed|ing|ion|ions)|drop(?:s|ped|ping)?|recreat(?:e|es|ed|ing|ion)"
    r"|restart(?:s|ed|ing)?|deploy(?:s|ed|ing|ment|ments)?|truncat(?:e|es|ed|ing)"
    r"|destroy(?:s|ed|ing)?|wip(?:e|es|ed|ing)|writ(?:e|es|ing))\b",
    re.IGNORECASE,
)


def is_fence_like(raw: str) -> bool:
    """A line that starts, at any indent, with ``` or ~~~ (a fence wherever it may be one)."""
    return _FENCE_LIKE.match(raw) is not None


def fence_open(raw: str, number: int) -> Fence | None:
    """The fence ``raw`` opens at the top level (indent at most 3), else ``None``."""
    match = _FENCE.match(raw)
    if match is None or (match["run"][0] == "`" and "`" in match["info"]):
        return None  # a backtick fence's info string may not hold a backtick (CommonMark 4.5)
    return Fence(match["run"][0], len(match["run"]), number)


def fence_closes(fence: Fence, raw: str) -> bool:
    """``raw`` closes ``fence``: the same character, at least as long, nothing after it."""
    match = _FENCE.match(raw)
    return (
        match is not None
        and match["run"][0] == fence.char
        and len(match["run"]) >= fence.length
        and not match["info"].strip()
    )


def is_heading(raw: str) -> bool:
    return _HEADING.match(raw) is not None


def is_comment_line(raw: str) -> bool:
    """A whole line that is one HTML comment (never rendered)."""
    return _COMMENT_LINE.fullmatch(raw) is not None


def opens_comment_block(raw: str) -> bool:
    """A line that starts an HTML comment block running past it (to a later ``-->``)."""
    return _COMMENT_START.match(raw) is not None and "-->" not in raw.split("<!--", 1)[1]


def opens_inline_comment(raw: str) -> bool:
    """A ``<!--`` inside a line of text that is not closed on that line."""
    return "<!--" in raw and "-->" not in raw.rsplit("<!--", 1)[1]


def markup(raw: str) -> str | None:
    """What in ``raw`` renders differently from its text, if anything (for a clause line)."""
    for pattern, name in _MARKUP:
        if pattern.search(raw):
            return name
    return None


def names_rule_subject(raw: str, ids: set[str]) -> str | None:
    """A tier, an operation, or one of the clause ``ids`` named in ``raw``, if any."""
    for pattern in (_TIER_WORDS, _ACTION_WORDS):
        if match := pattern.search(raw):
            return match.group()
    for clause_id in sorted(ids):
        if re.search(rf"(?<![\w-]){re.escape(clause_id)}(?![\w-])", raw):
            return clause_id
    return None
