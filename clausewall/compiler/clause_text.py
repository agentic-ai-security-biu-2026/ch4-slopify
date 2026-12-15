"""One rule of a runbook: its id, its sentence and where it stands; and the errors of a split.

One kind of list is read as rules, because it has a single meaning: a parent that ends in a bare
prohibition and a colon ("No agent may:"), with one level of sub-bullets that each complete it.
Each sub-bullet becomes a clause ``<id>-1``, ``<id>-2`` ..., whose sentence is the parent's words
followed by the sub-bullet's. A parent with a condition ("unless", "without", "only", "except",
"if") is not split: "unless: A; B" may mean A and B or A or B.
"""

import re
from dataclasses import dataclass

from clausewall.canonical import sha256_hex

RESERVED_IDS = frozenset({"baseline"})  # the @clause value of baseline permits

HEAD = re.compile(r"^\*\*(?P<id>[A-Za-z0-9][A-Za-z0-9_-]*)\*\*\s+—(?P<text>.*)$")

# ---- the lines of a runbook the splitter tells apart ----

ITEM = re.compile(r"^(?:[-*+]|\d+[.)])[ \t]+(?P<body>.*)$")
ANY_ITEM = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])(?:[ \t]+(?P<body>.*))?$")
NESTED_ITEM = re.compile(r"^[ \t]+(?:[-*+]|\d+[.)])[ \t]")

STRAY_HEAD = re.compile(r"\*\*[A-Za-z0-9][A-Za-z0-9_-]*\*\*\s+—")
# what a reader takes for a rule's head: a bold id, then an em or en dash; or a bold id with a
# digit (P1, PAY-2), then a colon or hyphen. "**Owner**: alice" is a label, not a rule.
RULE_SHAPED = re.compile(
    r"(?:\*\*|__)[A-Za-z0-9][A-Za-z0-9_-]*(?:\*\*|__)\s*[\u2012-\u2015\u2212]"
    r"|(?:\*\*|__)(?=[A-Za-z_-]*\d)[A-Za-z0-9][A-Za-z0-9_-]*(?:\*\*|__)\s*[:\uff1a\u2010\u2011-]"
)
# an HTML comment that says what it is and claims nothing ("TODO: spellcheck"), or that speaks to
# a Markdown tool; it is still read for what else it says
TOOL_NOTE = re.compile(r"(?:markdownlint|prettier)-[\w-]+", re.IGNORECASE)
NOTE_TO_SELF = re.compile(rf"(?:todo|fixme|xxx)\b|{TOOL_NOTE.pattern}", re.IGNORECASE)
SUB_ITEM = re.compile(r"^(?P<indent>[ \t]+)(?:[-*+]|\d+[.)])[ \t]+(?P<body>.*)$")
AGENT = re.compile(r"\bagents?\b", re.IGNORECASE)

# a prose line a person reads as a rule: a modal, a negation of permission, or a condition
RULE_WORDS = re.compile(
    r"\b(?:may|must|mustn['\u2019]?t|shall|never|cannot|can['\u2019]?t|unless|except|forbidden"
    r"|prohibited|banned|not allowed|not permitted|only if|requires? approval"
    r"|exempt(?:s|ed|ion|ions)?)\b",
    re.IGNORECASE,
)
# words that switch a rule off or set it aside: in prose they change nothing, so they are never
# passed over without a word
WAIVES = re.compile(
    r"\b(?:exempt(?:s|ed|ion|ions)?|waiv(?:e|es|ed|er|ers|ing)|suspen(?:d|ds|ded|ding|sion)"
    r"|lift(?:s|ed|ing)?|overrid(?:e|es|den|ing)|bypass(?:es|ed|ing)?|disabled?|relax(?:ed)?"
    r"|skip(?:s|ped)?|ignored?|on hold|no longer (?:applies|apply|holds?|in (?:force|effect))"
    r"|(?:do|does|did|is|are)(?:n['\u2019]t| not) (?:apply|enforced|in (?:force|effect)))\b",
    re.IGNORECASE,
)
# prose that forbids with none of RULE_WORDS: "Nobody touches prod on Fridays"
FORBIDS = re.compile(
    r"\b(?:nobody|no[- ]one|no (?:ai )?agents?|do not|don['\u2019]t|off[- ]limits|frozen)\b",
    re.IGNORECASE,
)
# who a rule may be about, and what it may hold: a sentence of the documentation with one of each
# may be policy whatever verb joins them ("Agents stay off prod at lunch")
ACTOR = re.compile(
    r"\b(?:agents?|engineers?|bots?|any(?:one|body)|every(?:one|body)|nobody|no[- ]one)\b",
    re.IGNORECASE,
)
PLACE_OR_TOOL = re.compile(
    r"\b(?:environments?|envs?|databases?|dbs?|[a-z]+(?:_[a-z]+)+)\b", re.IGNORECASE
)
GENERIC_VERBS = re.compile(  # verbs of a vocabulary that any prose uses ("Agents read this page")
    r"(?:perform|mak|make|report|read|us|use|call|invok|invoke|updat|update)(?:s|es|d|ed|ing)?"
)
# a parent a list completes: a bare prohibition, then a colon
_LIST_STEM = re.compile(
    r"^(?P<stem>.*\b(?:may|shall|may not|must not|shall not|cannot|can not|must never|may never"
    r"|can never|never|do not|don't|not allowed to|not permitted to|prohibited from"
    r"|forbidden to|forbidden from))\s*:$",
    re.IGNORECASE,
)
_CONDITION = re.compile(r"\b(?:unless|without|only|except|if|but)\b", re.IGNORECASE)


class ClauseError(ValueError):
    """The runbook cannot be split without guessing; ``problems`` holds one line per problem."""

    def __init__(self, message: str, problems: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.problems = problems or (message,)


class LineRefusal(Exception):  # noqa: N818 - collected into one ClauseError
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


def make(line: int, body: str, more: list[str], file: str) -> Clause:
    head = HEAD.match(body)
    if head is None:
        raise LineRefusal(line, "bullet must start with '**<id>** — '")
    text = normalize(" ".join([head["text"], *more]))
    if not text:
        raise LineRefusal(line, f"clause {head['id']} has an empty sentence")
    return Clause(head["id"], text, file, line, sha256_hex(text.encode("utf-8")))


def list_stem(line: int, body: str, more: list[str]) -> tuple[str, str]:
    """(id, stem) of a parent a list of sub-bullets completes; else a ``LineRefusal``."""
    parent = make(line, body, more, "")
    stem = _LIST_STEM.match(parent.text)
    if stem is None or _CONDITION.search(parent.text):
        raise LineRefusal(line, "nested list item; fold it into the clause")
    return parent.id, stem["stem"]


def list_clauses(
    file: str, head: tuple[str, str], subs: list[tuple[int, list[str]]]
) -> list[Clause]:
    clause_id, stem = head
    out = []
    for index, (line, parts) in enumerate(subs, start=1):
        item = re.sub(r"(?:[\s;,.]|\b(?:or|and)\b)+$", "", normalize(" ".join(parts)))
        if not item:
            raise LineRefusal(line, "empty list item")
        text = f"{stem} {item}."
        out.append(Clause(f"{clause_id}-{index}", text, file, line, sha256_hex(text.encode())))
    return out


def ids(clause_id: str) -> set[str]:
    """``clause_id`` and, for a clause split from a list (``P9-1``), its parent's id."""
    return {clause_id, clause_id.rsplit("-", 1)[0]} if "-" in clause_id else {clause_id}
