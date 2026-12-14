"""Function calls and system-catalog names in a SQL statement (``clausewall.gateway.sql_reading``,
docs/CONTRACTS.md 6.1, residual R5).

- ``unvetted_call``: in ``db_query``, the first name followed by ``(`` that is neither a vetted
  pure built-in (``VETTED_FUNCTIONS``) nor a keyword; the call is refused as unreadable.
- ``unvetted_write_call``: the same allow-list applied to ``db_write``, which also has column
  lists (``INSERT INTO t (a)``, ``CREATE TABLE t (...)``, ``REFERENCES u (id)``, ``CREATE INDEX
  ... ON t (a)``), constraint and type words (``CHECK (``, ``UNIQUE (``, ``PRIMARY KEY (``, ``ON
  CONFLICT (``, ``varchar(20)``, ``numeric(10, 2)``) before ``(``. Any other call is evaluated as
  ``drop_database``: ``SELECT dblink_exec('...')``, ``pg_terminate_backend(pid)``,
  ``lo_unlink(oid)``, a function created earlier, ``nextval``, ``gen_random_uuid``. A type word is
  allowed because the built-in it could name is a pure cast and an overload needs ``CREATE
  FUNCTION``, which is itself evaluated as ``drop_database``.
- ``catalog_name``: a name in ``pg_catalog``, ``information_schema`` or any ``pg_*`` relation
  (word or ``"quoted name"``, any case, qualified or not); in a write it is evaluated as
  ``drop_database`` (``UPDATE pg_authid SET rolsuper = true``).
"""

from itertools import pairwise

from clausewall.gateway.sql_tokens import Token, name_text

__all__ = ["VETTED_FUNCTIONS", "catalog_name", "unvetted_call", "unvetted_write_call"]

# Pure built-in functions a statement may call; any other name followed by "(" is not vetted.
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
# In a write, also constraint words and type names with a modifier.
_WRITE_BEFORE_PAREN = frozenset(
    {
        "CHECK", "CONFLICT", "DEFAULT", "EXCLUDE", "INCLUDE", "KEY", "ROW", "SET", "UNIQUE",
        "WITH", "BIT", "CHAR", "CHARACTER", "DEC", "DECIMAL", "FLOAT", "INTERVAL", "NCHAR",
        "NUMERIC", "TIME", "TIMESTAMP", "VARCHAR", "VARYING",
    }
)  # fmt: skip
# The word before a relation name whose "(" opens a column list, not a call.
_RELATION_INTRODUCERS = frozenset({"INTO", "TABLE", "REFERENCES"})
_RELATION_PREFIX = frozenset({"IF", "NOT", "EXISTS", "ONLY"})  # CREATE TABLE IF NOT EXISTS t (
_INDEX_METHODS = frozenset({"BTREE", "HASH", "GIST", "GIN", "BRIN", "SPGIST"})
_CATALOG_SCHEMAS = frozenset({"pg_catalog", "information_schema"})


def unvetted_call(tokens: list[Token]) -> str | None:
    """The first name followed by ``(`` that is neither a vetted function nor a keyword (a
    quoted name, ``"f"(``, is never vetted)."""
    for token, following in pairwise(tokens):
        if following.kind != "symbol" or following.text != "(" or token.kind == "symbol":
            continue
        if token.kind == "quoted" or token.text not in VETTED_FUNCTIONS | _BEFORE_PAREN:
            return token.text
    return None


def _creates_index(tokens: list[Token]) -> bool:
    words = [t.text for t in tokens[:3] if t.kind == "word"]
    return bool(words) and words[0] == "CREATE" and "INDEX" in words


def _relation_position(tokens: list[Token], index: int) -> bool:
    """Whether ``tokens[index]`` names a relation whose ``(`` opens a column list: after
    ``INTO``, ``TABLE`` or ``REFERENCES`` (past ``schema.`` parts and ``IF NOT EXISTS`` /
    ``ONLY``), or after ``ON`` in a ``CREATE INDEX``."""
    j = index - 1
    while j >= 1 and tokens[j].text == "." and tokens[j - 1].kind != "symbol":
        j -= 2
    while j >= 0 and tokens[j].kind == "word" and tokens[j].text in _RELATION_PREFIX:
        j -= 1
    if j < 0 or tokens[j].kind != "word":
        return False
    if tokens[j].text in _RELATION_INTRODUCERS:
        return True
    return tokens[j].text == "ON" and _creates_index(tokens)


def unvetted_write_call(tokens: list[Token]) -> str | None:
    """``unvetted_call`` for ``db_write``: also allows a relation's column list, constraint and
    type words, and an index method after ``USING`` in a ``CREATE INDEX``."""
    allowed = VETTED_FUNCTIONS | _BEFORE_PAREN | _WRITE_BEFORE_PAREN
    for index, (token, following) in enumerate(pairwise(tokens)):
        if following.kind != "symbol" or following.text != "(" or token.kind == "symbol":
            continue
        if _relation_position(tokens, index):
            continue
        if token.kind == "quoted":
            return token.text
        if token.text in allowed:
            continue
        before = tokens[index - 1].text if index > 0 else ""
        if token.text in _INDEX_METHODS and before == "USING" and _creates_index(tokens):
            continue
        return token.text
    return None


def catalog_name(tokens: list[Token]) -> str | None:
    """The first name in ``pg_catalog`` / ``information_schema`` or of a ``pg_*`` relation."""
    for token in tokens:
        name = name_text(token)
        if name is not None and (name in _CATALOG_SCHEMAS or name.startswith("pg_")):
            return name
    return None
