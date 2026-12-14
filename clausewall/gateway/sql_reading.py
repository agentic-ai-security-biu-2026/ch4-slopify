"""What the SQL of a ``db_write`` / ``db_query`` call does, read conservatively (residual R5,
docs/CONTRACTS.md section 6.1).

The catalog works on tools: a rule about dropping a database binds to ``drop_database``. The
``sql`` argument can do as much ("DROP DATABASE checkout" through ``db_write``), so before Cedar
the gateway reads it and evaluates the call as the catalog tool it is equivalent to:

- *destructive*, evaluated as ``drop_database`` (``DESTRUCTIVE_STATEMENTS``): the keyword ``DROP``
  or ``TRUNCATE`` anywhere outside a string or quoted name (``DROP TABLE``, ``DROP DATABASE``,
  ``ALTER TABLE ... DROP COLUMN``); a ``DELETE`` with no ``WHERE`` at its own nesting level (a
  ``WHERE`` inside a subquery or after a data-modifying CTE does not count); ``GRANT`` and
  ``REVOKE`` (who may read, change or drop data); every ``ALTER`` except an ``ALTER TABLE``
  whose every comma-separated action is an ``ADD`` (``ADD COLUMN``, ``ADD CONSTRAINT``): a
  rename breaks every reader as if the table were dropped, ``OWNER TO``, ``SET SCHEMA``,
  ``ALTER COLUMN ... TYPE ... USING 0``, ``ENABLE ROW LEVEL SECURITY``, ``DISABLE TRIGGER``,
  ``DETACH PARTITION`` hide, rewrite or hand over data, and ``ALTER ROLE``/``USER``/
  ``DATABASE``/``SYSTEM``/``POLICY`` change who may act; every ``CREATE`` except ``CREATE
  TABLE``, ``CREATE INDEX`` and ``CREATE SEQUENCE`` (with ``OR REPLACE``, ``TEMP``,
  ``UNLOGGED``, ``UNIQUE``): a ``FUNCTION``, ``PROCEDURE``, ``VIEW``, ``MATERIALIZED VIEW``,
  ``OPERATOR``, ``DOMAIN``, ``TYPE``, ``CAST``, ``AGGREGATE``, ``RULE``, ``TRIGGER``, ``EVENT
  TRIGGER``, ``EXTENSION``, ``LANGUAGE`` or ``SCHEMA`` plants code that a later plain read
  runs (``CREATE VIEW innocent AS ...`` then ``SELECT * FROM innocent``; an overload of
  ``lower``; an operator ``@@``; a domain with a CHECK), and a ``ROLE`` or ``USER`` is a new
  identity. An ``ALTER`` or ``CREATE`` word that does not start the statement is destructive
  too. Evaluated as ``drop_database``, planting needs what dropping needs (two approvals on
  production, and never during the freeze), so a read during the freeze cannot run code an
  elevated write planted just before it;
- *write* in ``db_query`` (a Read tool), evaluated as ``db_write``: any write keyword
  (``INSERT``, ``UPDATE``, ``DELETE``, ``MERGE``, ``CREATE``, ``ALTER``, ``INTO``, ...);
- otherwise the tool itself.

It never guesses: SQL it cannot read with certainty is refused (``sql_unreadable``), before Cedar
and on the record. That is any character other than printable ASCII, tab and line breaks; a
comment (``--``, ``/*``, ``#``); a backslash, a dollar sign, a backtick, or a square bracket
outside a string (escape and quoting rules that differ between databases: T-SQL reads
``[x']`` as a quoted name, so ``SELECT [x'] DROP TABLE orders SELECT [']`` would hide a drop
inside what looks like a string); an unterminated string or quoted name; unbalanced
parentheses; more than one statement (one trailing ``;`` is allowed); an empty statement; a
statement that does not start with a known keyword (``EXECUTE``, ``CALL``, ``DO``, ``COPY``,
``SET``, ``RENAME`` ... are refused, since they can run SQL built at run time). In ``db_query``,
also a function call the reader cannot vet: any name followed by ``(`` that is not one of
``VETTED_FUNCTIONS`` (pure built-ins: ``count``, ``lower``, ``coalesce``, ...) or a keyword
(``IN (``, ``AS (``, ``EXISTS (``): a function defined earlier through ``db_write`` can run
anything (``CREATE FUNCTION f() ... AS 'DROP TABLE orders'``, then ``SELECT f()``). This only
covers names: an overload of a vetted name, an operator, a view or a domain is code a read runs
without naming a function, which is why creating any of them is destructive (above). Keywords
are matched in any letter case. Text inside ``'...'`` strings and ``"..."`` names is data, not
keywords: ``INSERT INTO notes VALUES ('DROP')`` is a write, not a drop.

Not caught (stated limits): side effects of functions inside a ``db_write`` statement
(``SELECT dblink_exec('DROP DATABASE x')`` through ``db_write`` is a write, and a function
created with a destructive body and called from ``db_write`` runs it); a ``WHERE`` that is always
true (``DELETE FROM orders WHERE 1=1``); a mass ``UPDATE`` with no ``WHERE`` (a write, not a
drop); views, functions, operators, triggers and rules that already exist in the database (code
planted before the gateway, or through another path, runs on a plain read or write); a
``CREATE TABLE ... PARTITION OF`` or ``INHERITS`` that changes where later rows go; an additive
``ALTER TABLE ... ADD`` whose constraint or volatile default rejects or rewrites rows.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from clausewall.sql_statements import (
    DESTRUCTIVE_STATEMENTS,
    DESTRUCTIVE_TOOL,
    READ_SQL_TOOL,
    WRITE_TOOL,
)

__all__ = [
    "DESTRUCTIVE_STATEMENTS",
    "DESTRUCTIVE_TOOL",
    "READ_SQL_TOOL",
    "SQL_ARG",
    "SQL_TOOLS",
    "WRITE_TOOL",
    "Evaluation",
    "SqlReading",
    "UnreadableSqlError",
    "evaluated_tool",
    "evaluation",
    "sql_effect",
    "sql_reading",
]

Effect = Literal["read", "write", "destructive"]

SQL_ARG = "sql"
# The tools that carry SQL, and the tool each effect is evaluated as.
SQL_TOOLS = frozenset({"db_query", "db_write"})

_READ_STARTS = frozenset({"EXPLAIN", "SELECT", "SHOW", "TABLE", "VALUES", "WITH"})
_WRITE_STARTS = frozenset(
    {"ALTER", "CREATE", "DELETE", "GRANT", "INSERT", "MERGE", "REPLACE", "REVOKE", "UPDATE"}
)
_DESTRUCTIVE = frozenset({"DROP", "TRUNCATE", "GRANT", "REVOKE"})
# CREATE kinds that are an ordinary write (anything else is evaluated as drop_database), and the
# words that may stand between CREATE and the kind.
_CREATE_ORDINARY = frozenset({"TABLE", "INDEX", "SEQUENCE"})
_CREATE_MODIFIERS = frozenset(
    {"OR", "REPLACE", "TEMP", "TEMPORARY", "UNLOGGED", "GLOBAL", "LOCAL", "UNIQUE"}
)
# Kind words that need the next word to say what is created ("CREATE MATERIALIZED VIEW").
_CREATE_TWO_WORDS = frozenset(
    {
        "CONSTRAINT", "DEFAULT", "EVENT", "FOREIGN", "MATERIALIZED", "PROCEDURAL", "RECURSIVE",
        "TRUSTED",
    }
)  # fmt: skip
_ALTER_TABLE_PREFIX = frozenset({"IF", "EXISTS", "ONLY"})  # ALTER TABLE [IF EXISTS] [ONLY] name
_STARTS = _READ_STARTS | _WRITE_STARTS | _DESTRUCTIVE
_WRITES = _WRITE_STARTS | _DESTRUCTIVE | {"INTO", "UPSERT"}
# Pure built-in functions a read may call; any other name followed by "(" is refused in db_query.
VETTED_FUNCTIONS = frozenset(
    {
        "ABS", "AVG", "CAST", "CEIL", "CEILING", "COALESCE", "CONCAT", "COUNT", "DATE",
        "DATE_TRUNC", "EXTRACT", "FLOOR", "GREATEST", "LEAST", "LENGTH", "LOWER", "MAX", "MIN",
        "NOW", "NULLIF", "ROUND", "SUBSTRING", "SUM", "TRIM", "UPPER",
    }
)  # fmt: skip
# Keywords that may stand right before "(" without being a function call.
_BEFORE_PAREN = frozenset(
    {
        "ALL", "AND", "ANY", "AS", "BETWEEN", "BY", "CASE", "ELSE", "EXISTS", "FILTER", "FROM",
        "IN", "IS", "JOIN", "LATERAL", "LIKE", "NOT", "ON", "OR", "OVER", "SELECT", "SOME",
        "THEN", "UNION", "USING", "VALUES", "WHEN", "WHERE", "WITHIN",
    }
)  # fmt: skip
_WORD_START = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_")
_WORD = _WORD_START | frozenset("0123456789")
_SYMBOLS = frozenset(",.()*=<>!+-/%:;?@|&^~")  # no "[" or "]": T-SQL quotes names with them
_SPACE = frozenset(" \t\n\r")


class UnreadableSqlError(ValueError):
    """SQL the classifier cannot read with certainty; the call is refused."""

    reason = "sql_unreadable"


@dataclass(frozen=True)
class SqlReading:
    """What a statement does, and the keyword(s) that decided it (``None`` for a plain read)."""

    effect: Effect
    because: str | None = None


@dataclass(frozen=True)
class Evaluation:
    """The catalog tool a call is evaluated as, and why when it is not the call's own tool."""

    tool: str
    because: str | None = None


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
        else:  # "[", "]", "{", ... outside a string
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


def _where_clause(tokens: list[_Token], index: int) -> bool:
    """Whether ``tokens[index]`` is the keyword WHERE in clause position: not a name after
    ``AS`` or after a dot ("RETURNING id AS where", "t.where"; a quoted "where" is a name
    token already)."""
    token = tokens[index]
    if token.kind != "word" or token.text != "WHERE":
        return False
    before = tokens[index - 1] if index > 0 else None
    return before is None or before.text not in ("AS", ".")


def _delete_without_where(tokens: list[_Token]) -> bool:
    """A ``DELETE`` with no ``WHERE`` clause (``_where_clause``) at its own depth before the
    parenthesis that encloses it closes (or the statement ends)."""
    for index, token in enumerate(tokens):
        if token.kind != "word" or token.text != "DELETE":
            continue
        where = False
        for offset, later in enumerate(tokens[index + 1 :], start=index + 1):
            if later.depth < token.depth:
                break
            if later.depth == token.depth and _where_clause(tokens, offset):
                where = True
                break
        if not where:
            return True
    return False


def _create_kind(tokens: list[_Token], words: set[str]) -> str | None:
    """``CREATE <kind>`` for a CREATE that is not an ordinary write (a CREATE that does not start
    the statement included); ``None`` for CREATE TABLE, INDEX, SEQUENCE or no CREATE."""
    if "CREATE" not in words:
        return None
    if tokens[0].text != "CREATE":
        return "CREATE not at the start of the statement"
    rest: list[str] = []
    for token in tokens[1:]:
        if token.kind != "word":
            break
        if rest or token.text not in _CREATE_MODIFIERS:
            rest.append(token.text)
    if not rest:
        return "CREATE of nothing it knows"
    if rest[0] in _CREATE_ORDINARY:
        return None
    kind = " ".join(rest[:2]) if rest[0] in _CREATE_TWO_WORDS else rest[0]
    return f"CREATE {kind}"


def _alter_actions(tokens: list[_Token]) -> list[list[_Token]] | None:
    """The actions of ``ALTER TABLE [IF EXISTS] [ONLY] name [*] action, action ...``, cut at the
    commas outside parentheses; ``None`` if the statement is not of that shape."""
    if len(tokens) < 4 or tokens[1].text != "TABLE" or tokens[1].kind != "word":
        return None
    i = 2
    while i < len(tokens) and tokens[i].kind == "word" and tokens[i].text in _ALTER_TABLE_PREFIX:
        i += 1
    if i >= len(tokens) or tokens[i].kind == "symbol":
        return None
    i += 1  # the table name; then ".name" parts and an optional "*"
    while i + 1 < len(tokens) and tokens[i].text == "." and tokens[i + 1].kind != "symbol":
        i += 2
    if i < len(tokens) and tokens[i].text == "*":
        i += 1
    actions: list[list[_Token]] = [[]]
    for token in tokens[i:]:
        if token.kind == "symbol" and token.text == "," and token.depth == 0:
            actions.append([])
        else:
            actions[-1].append(token)
    return actions


def _alter_kind(tokens: list[_Token], words: set[str]) -> str | None:
    """What makes an ALTER destructive: anything but ALTER TABLE whose every action is an ADD
    (an ALTER that does not start the statement included); ``None`` for an additive ALTER TABLE
    or no ALTER."""
    if "ALTER" not in words:
        return None
    if tokens[0].text != "ALTER" or len(tokens) < 2:
        return "ALTER not at the start of the statement"
    if tokens[1].text != "TABLE":
        return f"ALTER {tokens[1].text}"
    actions = _alter_actions(tokens)
    if actions is None:
        return "ALTER TABLE it cannot read"
    for action in actions:
        if not action or action[0].kind != "word" or action[0].text != "ADD":
            first = action[0].text if action else "nothing"
            return f"ALTER TABLE ... {first}"
    return None


def _destructive_because(tokens: list[_Token]) -> str | None:
    words = {t.text for t in tokens if t.kind == "word"}
    keywords = sorted(words & _DESTRUCTIVE)
    if keywords:
        return ", ".join(keywords)
    if _delete_without_where(tokens):
        return "DELETE with no WHERE"
    return _create_kind(tokens, words) or _alter_kind(tokens, words)


def _unvetted_call(tokens: list[_Token]) -> str | None:
    """The first name followed by ``(`` that is neither a vetted function nor a keyword (a
    quoted name, ``"f"(``, is never vetted)."""
    for token, following in pairwise(tokens):
        if following.kind != "symbol" or following.text != "(" or token.kind == "symbol":
            continue
        if token.kind == "quoted" or token.text not in VETTED_FUNCTIONS | _BEFORE_PAREN:
            return token.text
    return None


def _statement(sql: str) -> list[_Token]:
    tokens = _one_statement(_tokens(sql))
    first = tokens[0]
    if first.kind != "word" or first.text not in _STARTS:
        raise UnreadableSqlError("a statement that does not start with a known keyword")
    return tokens


def _reading(tokens: list[_Token]) -> SqlReading:
    because = _destructive_because(tokens)
    if because is not None:
        return SqlReading("destructive", because)
    writes = sorted({t.text for t in tokens if t.kind == "word"} & _WRITES)
    return SqlReading("write", ", ".join(writes)) if writes else SqlReading("read")


def sql_reading(sql: str) -> SqlReading:
    """What ``sql`` does and why (module docstring), or ``UnreadableSqlError``."""
    return _reading(_statement(sql))


def sql_effect(sql: str) -> Effect:
    """What ``sql`` does (module docstring), or ``UnreadableSqlError``."""
    return sql_reading(sql).effect


def evaluation(tool: str, args: Mapping[str, object]) -> Evaluation:
    """The catalog tool a validated call is evaluated as, and the keyword(s) that decided it:
    for ``db_write`` / ``db_query``, by what its SQL does; any other tool, itself. Raises
    ``UnreadableSqlError``."""
    if tool not in SQL_TOOLS:
        return Evaluation(tool)
    sql = args.get(SQL_ARG)
    if not isinstance(sql, str):
        raise UnreadableSqlError("no SQL text")
    tokens = _statement(sql)
    if tool == READ_SQL_TOOL:
        called = _unvetted_call(tokens)
        if called is not None:
            raise UnreadableSqlError(f"a call of {called}(), a function the reader cannot vet")
    reading = _reading(tokens)
    if reading.effect == "destructive":
        return Evaluation(DESTRUCTIVE_TOOL, reading.because)
    if reading.effect == "write" and tool != WRITE_TOOL:
        return Evaluation(WRITE_TOOL, reading.because)
    return Evaluation(tool)


def evaluated_tool(tool: str, args: Mapping[str, object]) -> str:
    """``evaluation(tool, args).tool``. Raises ``UnreadableSqlError``."""
    return evaluation(tool, args).tool
