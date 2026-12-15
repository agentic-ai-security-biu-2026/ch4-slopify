"""The few CommonMark block rules the runbook splitter needs (``clauses.py``), and nothing more.

The splitter's promise is that what a reviewer sees in rendered Markdown is what compiles. These
helpers recognise the structures that would break that promise if read line by line: line endings
(only ``\\n``, ``\\r\\n`` and ``\\r`` end a line, 2.1; any other control, separator or invisible
format character is refused), tab stops of four columns (2.2), fenced code (backtick or tilde
fences, closed only by the same character at least as long, 4.5), indented code (4.4), thematic
breaks and setext underlines (4.1, 4.3), ATX headings (``#`` then a space, so ``#incidents`` is
text, 4.2), HTML comments (one line, or a block that runs to the line holding ``-->``, 4.6), and
inline markup a clause must not hold (HTML, strikethrough). They also say whether text names
something a rule would: a tier, an operation, or a clause id given earlier; and which lines mark
the runbook's rules section.
"""

import re
import unicodedata
from dataclasses import dataclass

from clausewall.compiler.lexicon import LEXICON

TAB_STOP = 4


@dataclass(frozen=True)
class Fence:
    char: str  # "`" or "~"
    length: int  # at least 3
    line: int  # 1-based line of the opening fence
    base: int = 0  # column of the container (a list item's text) the fence sits in


_LINE_END = re.compile(r"\r\n|\r|\n")
_SUSPECT = re.compile(r"[^\t\n\r\x20-\x7e]")
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
_FENCE = re.compile(r"^(?P<indent> {0,3})(?P<run>`{3,}|~{3,})(?P<info>.*)$")
_FENCE_LIKE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_ATX = re.compile(r"^ {0,3}(?P<level>#{1,6})(?:[ \t]+(?P<text>.*?))??(?:[ \t]+#+)?[ \t]*$")
_THEMATIC_BREAK = re.compile(r"[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*")
_SETEXT_UNDERLINE = re.compile(r"[ \t]*(?P<run>=+|-+)[ \t]*")
_COMMENT_LINE = re.compile(r"\s*<!--(?:(?!-->).)*-->\s*")
_COMMENT_START = re.compile(r"^ {0,3}<!--")
_REGION_MARKER = re.compile(r"[ \t]*<!--[ \t]*clausewall:(?P<kind>rules|end)[ \t]*-->[ \t]*", re.I)
RULES_HEADINGS = frozenset({"rules", "clausewall rules"})
# headings that look like a rules section but do not mark one ("## Policy" may well be prose):
# a runbook that has one and no marker is told to rename it, never read as if it had been
_NEAR_RULES = re.compile(
    r"\b(?:rules?|polic(?:y|ies)|guardrails?|guidelines|restrictions|controls)\b", re.IGNORECASE
)
# a line that starts a raw HTML block (CommonMark 4.6): a tag, "<!...>" or "<?...>", but not a
# comment (read apart) nor an autolink ("<https://...>", which renders as its text)
_HTML_BLOCK = re.compile(r"^ {0,3}<(?!!--)(?![A-Za-z][A-Za-z0-9+.-]{1,31}:)(?:[A-Za-z/!?])")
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


def split_lines(markdown: str) -> list[str]:
    """The lines of ``markdown``, split only where CommonMark ends a line (not at ``\\x0b`` ...).

    A byte-order mark at the very start is metadata, not text, and is dropped.
    """
    text = markdown.removeprefix("\ufeff")
    lines = _LINE_END.split(text)
    if lines and lines[-1] == "":
        lines.pop()  # the newline that ends the last line does not start another
    return lines


def hidden_characters(raw: str) -> list[str]:
    """Code points in ``raw`` that are invisible or break lines elsewhere than in CommonMark.

    Controls (other than tab), line and paragraph separators, and format characters (zero-width
    spaces and joiners, bidi overrides, soft hyphens ...): rendered, they show nothing or reorder
    text, so the reviewer and the compiler would read different words or different lines.
    """
    return [
        f"U+{ord(ch):04X}"
        for ch in _SUSPECT.findall(raw)
        if unicodedata.category(ch) in _HIDDEN_CATEGORIES
    ]


def advance(column: int, char: str) -> int:
    """The column after ``char`` at ``column`` (a tab moves to the next stop of four)."""
    return column + TAB_STOP - column % TAB_STOP if char == "\t" else column + 1


def indent_of(raw: str) -> int:
    """Leading whitespace of ``raw`` in columns."""
    column = 0
    for char in raw:
        if char not in " \t":
            break
        column = advance(column, char)
    return column


def content_column(raw: str, body_start: int) -> int:
    """The column where a list item's text starts; ``body_start`` is its index in ``raw``.

    CommonMark 5.2: the text starts after the marker and the spaces that follow it, unless those
    are five columns or more (then the item holds indented code) or there is no text.
    """
    lead = len(raw) - len(raw.lstrip(" \t"))
    column, marker_end, in_marker = 0, -1, False
    for index, char in enumerate(raw[:body_start]):
        if index >= lead and char not in " \t":
            in_marker = True
        elif in_marker and marker_end < 0:
            marker_end = column
        column = advance(column, char)
    if marker_end < 0:
        marker_end = column
    if column - marker_end > TAB_STOP or body_start >= len(raw) or column == marker_end:
        return marker_end + 1
    return column


def dedent(raw: str, columns: int) -> str:
    """``raw`` without its first ``columns`` columns of indentation (a tab split into spaces)."""
    column = index = 0
    while index < len(raw) and raw[index] in " \t" and column < columns:
        column = advance(column, raw[index])
        index += 1
    return " " * max(column - columns, 0) + raw[index:]


def is_fence_like(raw: str) -> bool:
    """A line that starts, at any indent, with ``` or ~~~ (a fence wherever it may be one)."""
    return _FENCE_LIKE.match(raw) is not None


def fence_open(raw: str, number: int, base: int = 0) -> Fence | None:
    """The fence ``raw`` opens in a container whose text starts at ``base``, else ``None``."""
    match = _FENCE.match(dedent(raw, base)) if indent_of(raw) >= base else None
    if match is None or (match["run"][0] == "`" and "`" in match["info"]):
        return None  # a backtick fence's info string may not hold a backtick (CommonMark 4.5)
    return Fence(match["run"][0], len(match["run"]), number, base)


def fence_closes(fence: Fence, raw: str) -> bool:
    """``raw`` closes ``fence``: the same character, at least as long, nothing after it."""
    match = _FENCE.match(dedent(raw, fence.base))
    return (
        match is not None
        and match["run"][0] == fence.char
        and len(match["run"]) >= fence.length
        and not match["info"].strip()
    )


def is_heading(raw: str) -> bool:
    return _HEADING.match(raw) is not None


def heading_parts(raw: str) -> tuple[int, str]:
    """(level, text) of an ATX heading line (``is_heading`` must hold)."""
    match = _ATX.match(raw)
    if match is None:  # "# a #b": the closing run needs a space before it; keep the text whole
        stripped = raw.strip()
        level = len(stripped) - len(stripped.lstrip("#"))
        return level, stripped[level:].strip()
    return len(match["level"]), (match["text"] or "").strip()


def is_rules_heading(text: str) -> bool:
    """A heading that opens the rules section ("Rules", "Clausewall rules", any case)."""
    return " ".join(text.split()).casefold() in RULES_HEADINGS


def is_near_rules_heading(text: str) -> bool:
    """A heading a reader may take for the rules section that does not mark it ("Rules for
    agents", "Agent rules", "Policy", "Guardrails")."""
    return not is_rules_heading(text) and _NEAR_RULES.search(text) is not None


def is_html_block(raw: str) -> bool:
    """A line that opens a raw HTML block (``<div hidden>``, ``<details>``, ``</div>``): what it
    renders, or hides, is not what its text says, so it is never part of the rules section."""
    return _HTML_BLOCK.match(raw) is not None


def region_marker(raw: str) -> str | None:
    """``"rules"`` or ``"end"`` for a ``<!-- clausewall:rules -->`` / ``:end`` line, else None."""
    match = _REGION_MARKER.fullmatch(raw)
    return match["kind"].lower() if match else None


def is_thematic_break(raw: str) -> bool:
    """``***``, ``---``, ``___`` (three or more, spaces allowed between); indent checked apart."""
    return _THEMATIC_BREAK.fullmatch(raw) is not None


def setext_level(raw: str) -> int:
    """1 for a ``===`` underline, 2 for ``---``, 0 if ``raw`` is neither."""
    match = _SETEXT_UNDERLINE.fullmatch(raw)
    return 0 if match is None else (1 if match["run"][0] == "=" else 2)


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
