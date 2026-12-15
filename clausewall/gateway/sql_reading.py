"""What the SQL of a ``db_write`` / ``db_query`` call does, read conservatively (residual R5,
docs/CONTRACTS.md section 6.1).

The catalog works on tools: a rule about dropping a database binds to ``drop_database``. The
``sql`` argument can do as much ("DROP DATABASE checkout" through ``db_write``), so before Cedar
the gateway reads it and evaluates the call as the catalog tool it is equivalent to:

- *destructive*, evaluated as ``drop_database`` (``DESTRUCTIVE_STATEMENTS``): the keyword ``DROP``
  or ``TRUNCATE`` anywhere outside a string or quoted name (``DROP TABLE``, ``DROP DATABASE``,
  ``ALTER TABLE ... DROP COLUMN``); a write that reaches every row or nests a write
  (``sql_scope``: a ``DELETE`` or ``UPDATE`` unless its whole ``WHERE`` is of a small known
  shape, comparisons joined by ``AND``, one of which pins its rows to literal values, ``WHERE id =
  42`` or ``WHERE id IN (1, 2)``; so no
  ``WHERE``, ``WHERE id > 0``, ``WHERE id = id + 0``, ``BETWEEN``, ``LIKE``, a join through
  ``USING``/``FROM``/``JOIN`` are all destructive, and so is a pin on a value the same in every
  row, ``WHERE tableoid = 16384`` or ``WHERE utc_date = '...'``; an ``INSERT`` from a query that
  rewrites the rows it collides with, ``INSERT ... SELECT ... ON CONFLICT DO UPDATE``, ``ON
  DUPLICATE KEY UPDATE``, or a ``REPLACE ... SELECT``; an ``INSERT``/``UPDATE``/``DELETE``/``MERGE``
  inside parentheses, ``WITH d AS (DELETE ...)``; any ``MERGE``, an ``INSERT``-only one
  included, since its ``WHEN`` branches are not read); in a write, a system-catalog name
  (``sql_calls``: ``pg_catalog``, ``information_schema``, any ``pg_*``: ``UPDATE pg_authid SET
  rolsuper = true``); any other write that is not, from first token to last, one of the plain
  shapes of ``sql_shapes`` (``INSERT INTO t [(...)] VALUES (...)``, ``CREATE TABLE t (...)``, ...:
  an unknown clause, database or second statement is never a plain write, so ``INSERT OVERWRITE``,
  ``CREATE OR REPLACE TABLE``, an upsert whose rows are not plain literals and ``CREATE TABLE ...
  PARTITION OF`` are destructive); a T-SQL second statement with no ``;`` before it (``SELECT 1
  EXEC ...``, ``_SECOND_STATEMENT``); in ``db_write`` only, any statement (a ``SELECT``
  included) that names the system catalog or calls a function not in ``VETTED_FUNCTIONS``
  (``SELECT dblink_exec(...)``,
  ``pg_terminate_backend``, ``lo_unlink``, a function created earlier; column lists, constraint
  and type words before ``(`` are not calls); ``GRANT`` and
  ``REVOKE`` (who may read, change or drop data); every ``ALTER`` except an ``ALTER TABLE``
  whose every comma-separated action is an ``ADD`` (``ADD COLUMN``, ``ADD CONSTRAINT``): a
  rename breaks every reader as if the table were dropped, ``OWNER TO``, ``SET SCHEMA``,
  ``ALTER COLUMN ... TYPE ... USING 0``, ``ENABLE ROW LEVEL SECURITY``, ``DISABLE TRIGGER``,
  ``DETACH PARTITION`` hide, rewrite or hand over data, and ``ALTER ROLE``/``USER``/
  ``DATABASE``/``SYSTEM``/``POLICY`` change who may act; every ``CREATE`` except ``CREATE
  TABLE``, ``CREATE INDEX`` and ``CREATE SEQUENCE`` (with ``TEMP``, ``UNLOGGED``, ``UNIQUE``;
  never ``OR REPLACE``, which drops what was there): a ``FUNCTION``, ``PROCEDURE``, ``VIEW``,
  ``MATERIALIZED VIEW``,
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

Not caught (stated limits): a literal pin that still matches many rows (``WHERE tenant =
'acme'``, ``WHERE status = 'pending' AND ...``);
views, operators, triggers, rules and overloads of a vetted name that already exist in the
database (code planted before the gateway, or through another path, runs on a plain read or write
without naming an unvetted function); an additive ``ALTER TABLE ... ADD`` whose constraint or
volatile default rejects or rewrites rows.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from clausewall.gateway.sql_calls import (
    VETTED_FUNCTIONS,
    catalog_name,
    unvetted_call,
    unvetted_write_call,
)
from clausewall.gateway.sql_scope import mass_write
from clausewall.gateway.sql_shapes import unknown_shape
from clausewall.gateway.sql_tokens import Token, UnreadableSqlError, one_statement
from clausewall.gateway.sql_tokens import tokens as tokenize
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
    "VETTED_FUNCTIONS",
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
# T-SQL needs no ";" between statements, so these reserved words inside another statement start a
# second one: SELECT 1 EXEC sp_executesql 'DROP TABLE orders'.
_SECOND_STATEMENT = frozenset(
    {"DBCC", "DENY", "EXEC", "EXECUTE", "KILL", "RECONFIGURE", "RESTORE", "SHUTDOWN"}
)
_ALTER_TABLE_PREFIX = frozenset({"IF", "EXISTS", "ONLY"})  # ALTER TABLE [IF EXISTS] [ONLY] name
_STARTS = _READ_STARTS | _WRITE_STARTS | _DESTRUCTIVE
_WRITES = _WRITE_STARTS | _DESTRUCTIVE | {"INTO", "UPSERT"}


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


def _create_kind(tokens: list[Token], words: set[str]) -> str | None:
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
        replaces = tokens[1].text == "OR" and tokens[1].kind == "word"
        return f"CREATE OR REPLACE {rest[0]}" if replaces else None
    kind = " ".join(rest[:2]) if rest[0] in _CREATE_TWO_WORDS else rest[0]
    return f"CREATE {kind}"


def _alter_actions(tokens: list[Token]) -> list[list[Token]] | None:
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
    actions: list[list[Token]] = [[]]
    for token in tokens[i:]:
        if token.kind == "symbol" and token.text == "," and token.depth == 0:
            actions.append([])
        else:
            actions[-1].append(token)
    return actions


def _alter_kind(tokens: list[Token], words: set[str]) -> str | None:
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


def _second_statement(tokens: list[Token]) -> str | None:
    """The first word that starts a second T-SQL statement, not a name after ``AS`` or a dot."""
    for before, token in pairwise(tokens):
        named = before.text in ("AS", ".") and before.kind != "quoted"
        if token.kind == "word" and token.text in _SECOND_STATEMENT and not named:
            return f"{token.text} inside another statement"
    return None


def _destructive_because(tokens: list[Token]) -> str | None:
    words = {t.text for t in tokens if t.kind == "word"}
    keywords = sorted(words & _DESTRUCTIVE)
    if keywords:
        return ", ".join(keywords)
    because = mass_write(tokens) or _create_kind(tokens, words) or _alter_kind(tokens, words)
    because = because or _second_statement(tokens)
    if because is None and words & _WRITES:
        catalog = catalog_name(tokens)
        because = f"the system catalog {catalog}" if catalog else None
    return because


def _write_tool_because(tokens: list[Token]) -> str | None:
    """What makes any ``db_write`` statement (a ``SELECT`` included) destructive beyond
    ``_destructive_because``: a system-catalog name, or a call of a function not vetted."""
    catalog = catalog_name(tokens)
    if catalog is not None:
        return f"the system catalog {catalog}"
    called = unvetted_write_call(tokens)
    return None if called is None else f"a call of {called}(), a function the reader cannot vet"


def _statement(sql: str) -> list[Token]:
    statement = one_statement(tokenize(sql))
    first = statement[0]
    if first.kind != "word" or first.text not in _STARTS:
        raise UnreadableSqlError("a statement that does not start with a known keyword")
    return statement


def _reading(tokens: list[Token]) -> SqlReading:
    because = _destructive_because(tokens)
    if because is not None:
        return SqlReading("destructive", because)
    writes = sorted({t.text for t in tokens if t.kind == "word"} & _WRITES)
    return SqlReading("write", ", ".join(writes)) if writes else SqlReading("read")


def _unknown_write(tokens: list[Token], reading: SqlReading) -> str | None:
    """Why a write that nothing above calls destructive is not a plain one either: it is not one
    of the shapes the reader knows (``sql_shapes``)."""
    return unknown_shape(tokens) if reading.effect == "write" else None


def sql_reading(sql: str) -> SqlReading:
    """What ``sql`` does and why (module docstring), or ``UnreadableSqlError``."""
    tokens = _statement(sql)
    reading = _reading(tokens)
    unknown = _unknown_write(tokens, reading)
    return reading if unknown is None else SqlReading("destructive", unknown)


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
        called = unvetted_call(tokens)
        if called is not None:
            raise UnreadableSqlError(f"a call of {called}(), a function the reader cannot vet")
    reading = _reading(tokens)
    if reading.effect == "destructive":
        return Evaluation(DESTRUCTIVE_TOOL, reading.because)
    if tool == WRITE_TOOL:
        because = _write_tool_because(tokens)
        if because is not None:
            return Evaluation(DESTRUCTIVE_TOOL, because)
    unknown = _unknown_write(tokens, reading)
    if unknown is not None:
        return Evaluation(DESTRUCTIVE_TOOL, unknown)
    if reading.effect == "write" and tool != WRITE_TOOL:
        return Evaluation(WRITE_TOOL, reading.because)
    return Evaluation(tool)


def evaluated_tool(tool: str, args: Mapping[str, object]) -> str:
    """``evaluation(tool, args).tool``. Raises ``UnreadableSqlError``."""
    return evaluation(tool, args).tool
