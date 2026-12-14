"""What the SQL of a ``db_write`` / ``db_query`` call does, read conservatively (residual R5,
docs/CONTRACTS.md section 6.1).

The catalog works on tools: a rule about dropping a database binds to ``drop_database``. The
``sql`` argument can do as much ("DROP DATABASE checkout" through ``db_write``), so before Cedar
the gateway reads it and evaluates the call as the catalog tool it is equivalent to:

- *destructive*, evaluated as ``drop_database``: the keyword ``DROP`` or ``TRUNCATE`` anywhere
  outside a string or quoted name (``DROP TABLE``, ``DROP DATABASE``, ``ALTER TABLE ... DROP
  COLUMN``), or a ``DELETE`` with no ``WHERE`` at its own nesting level (a ``WHERE`` inside a
  subquery or after a data-modifying CTE does not count);
- *write* in ``db_query`` (a Read tool), evaluated as ``db_write``: any write keyword
  (``INSERT``, ``UPDATE``, ``DELETE``, ``MERGE``, ``CREATE``, ``ALTER``, ``INTO``, ...);
- otherwise the tool itself.

It never guesses: SQL it cannot read with certainty is refused (``sql_unreadable``), before Cedar
and on the record. That is any character other than printable ASCII, tab and line breaks; a
comment (``--``, ``/*``, ``#``); a backslash, a dollar sign or a backtick (escape and quoting
rules that differ between databases); an unterminated string or quoted name; unbalanced
parentheses; more than one statement (one trailing ``;`` is allowed); an empty statement; a
statement that does not start with a known keyword (``EXECUTE``, ``CALL``, ``DO``, ``COPY``,
``SET`` ... are refused, since they can run SQL built at run time). Keywords are matched in any
letter case. Text inside ``'...'`` strings and ``"..."`` names is data, not keywords: ``INSERT
INTO notes VALUES ('DROP')`` is a write, not a drop.

Not caught (stated limits): side effects of functions inside an ordinary statement
(``SELECT dblink_exec('DROP DATABASE x')``, ``SELECT pg_terminate_backend(...)``); a ``WHERE`` that
is always true (``DELETE FROM orders WHERE 1=1``); a mass ``UPDATE`` with no ``WHERE`` (a write,
not a drop); triggers and rules on the database side.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

Effect = Literal["read", "write", "destructive"]

SQL_ARG = "sql"
# The tools that carry SQL, and the tool each effect is evaluated as.
SQL_TOOLS = frozenset({"db_query", "db_write"})
DESTRUCTIVE_TOOL = "drop_database"
WRITE_TOOL = "db_write"

_READ_STARTS = frozenset({"EXPLAIN", "SELECT", "SHOW", "TABLE", "VALUES", "WITH"})
_WRITE_STARTS = frozenset(
    {"ALTER", "CREATE", "DELETE", "GRANT", "INSERT", "MERGE", "REPLACE", "REVOKE", "UPDATE"}
)
_DESTRUCTIVE = frozenset({"DROP", "TRUNCATE"})
_STARTS = _READ_STARTS | _WRITE_STARTS | _DESTRUCTIVE
_WRITES = _WRITE_STARTS | _DESTRUCTIVE | {"INTO", "UPSERT"}
_WORD_START = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_")
_WORD = _WORD_START | frozenset("0123456789")
_SYMBOLS = frozenset(",.()*=<>!+-/%:;?@[]|&^~")
_SPACE = frozenset(" \t\n\r")


class UnreadableSqlError(ValueError):
    """SQL the classifier cannot read with certainty; the call is refused."""

    reason = "sql_unreadable"


@dataclass(frozen=True)
class _Token:
    kind: Literal["word", "symbol", "quoted"]
    text: str  # words upper-cased
    depth: int  # parentheses open around it


def _quoted_end(sql: str, start: int) -> int:
    """Index just past the string or quoted name opening at ``start``; a doubled quote is an
    escaped quote inside it."""
    quote, i = sql[start], start + 1
    while i < len(sql):
        if sql[i] == quote:
            if i + 1 < len(sql) and sql[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    raise UnreadableSqlError("an unterminated string or quoted name")


def _refuse_characters(sql: str) -> None:
    for character in sql:
        if not (character in _SPACE or " " <= character <= "~"):
            raise UnreadableSqlError("a character other than printable ASCII")
        if character in "\\$`#":
            raise UnreadableSqlError(f"the character {character!r}")
    if "--" in sql or "/*" in sql:  # also inside strings: refused rather than reasoned about
        raise UnreadableSqlError("a comment")


def _tokens(sql: str) -> list[_Token]:
    _refuse_characters(sql)
    tokens: list[_Token] = []
    depth, i = 0, 0
    while i < len(sql):
        character = sql[i]
        if character in _SPACE:
            i += 1
        elif character in "'\"":
            end = _quoted_end(sql, i)
            tokens.append(_Token("quoted", sql[i:end], depth))
            i = end
        elif character in _WORD:
            end = i
            while end < len(sql) and sql[end] in _WORD:
                end += 1
            tokens.append(_Token("word", sql[i:end].upper(), depth))
            i = end
        elif character in _SYMBOLS:
            if character == ")":
                depth -= 1
                if depth < 0:
                    raise UnreadableSqlError("unbalanced parentheses")
            tokens.append(_Token("symbol", character, depth))
            if character == "(":
                depth += 1
            i += 1
        else:
            raise UnreadableSqlError(f"the character {character!r}")
    if depth != 0:
        raise UnreadableSqlError("unbalanced parentheses")
    return tokens


def _one_statement(tokens: list[_Token]) -> list[_Token]:
    """The tokens of the only statement; one trailing ``;`` is allowed."""
    if tokens and tokens[-1].text == ";":
        tokens = tokens[:-1]
    if any(t.kind == "symbol" and t.text == ";" for t in tokens):
        raise UnreadableSqlError("more than one statement")
    if not tokens:
        raise UnreadableSqlError("an empty statement")
    return tokens


def _delete_without_where(tokens: list[_Token]) -> bool:
    """A ``DELETE`` with no ``WHERE`` at its own depth before the parenthesis that encloses it
    closes (or the statement ends)."""
    for index, token in enumerate(tokens):
        if token.kind != "word" or token.text != "DELETE":
            continue
        where = False
        for later in tokens[index + 1 :]:
            if later.depth < token.depth:
                break
            if later.kind == "word" and later.text == "WHERE" and later.depth == token.depth:
                where = True
                break
        if not where:
            return True
    return False


def sql_effect(sql: str) -> Effect:
    """What ``sql`` does (module docstring), or ``UnreadableSqlError``."""
    tokens = _one_statement(_tokens(sql))
    first = tokens[0]
    if first.kind != "word" or first.text not in _STARTS:
        raise UnreadableSqlError("a statement that does not start with a known keyword")
    words = {t.text for t in tokens if t.kind == "word"}
    if words & _DESTRUCTIVE or _delete_without_where(tokens):
        return "destructive"
    return "write" if words & _WRITES else "read"


def evaluated_tool(tool: str, args: Mapping[str, object]) -> str:
    """The catalog tool a validated call is evaluated as: for ``db_write`` / ``db_query``, by
    what its SQL does; any other tool, itself. Raises ``UnreadableSqlError``."""
    if tool not in SQL_TOOLS:
        return tool
    sql = args.get(SQL_ARG)
    if not isinstance(sql, str):
        raise UnreadableSqlError("no SQL text")
    effect = sql_effect(sql)
    if effect == "destructive":
        return DESTRUCTIVE_TOOL
    if effect == "write":
        return WRITE_TOOL
    return tool
