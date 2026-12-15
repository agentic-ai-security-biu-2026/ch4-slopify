"""The statement shapes a plain write may have (``clausewall.gateway.sql_reading``,
docs/CONTRACTS.md 6.1, residual R5). An allow-list: a write that is not, from its first token to
its last, one of these is evaluated as ``drop_database``, so a clause of another database
(``INSERT OVERWRITE``, ``CREATE TABLE ... CLONE``), a second statement with no ``;`` between
(T-SQL) or a name that looks like a keyword (``INSERT INTO orders AS value SELECT ...``) needs no
rule of its own.

- ``DELETE FROM [ONLY] t [[AS] a] WHERE ... [tail]`` and ``UPDATE [ONLY] t [[AS] a] SET c = v, ...
  WHERE ... [tail]``; tail: ``ORDER BY``, ``LIMIT n``, ``RETURNING``. The target may not be a name
  defined by the statement's own ``WITH``: T-SQL writes through it, and ``WITH x AS (SELECT 1 AS
  id, total FROM orders) DELETE FROM x WHERE id = 1`` pins nothing. The
  ``WHERE`` must pin its rows (``sql_expressions.pinned_condition``).
- ``INSERT [IGNORE | OR IGNORE | OR REPLACE] INTO t [AS a] [(c, ...)] [OVERRIDING ... VALUE]`` with
  ``VALUES (...), ...``, ``DEFAULT VALUES``, MySQL's ``SET c = v`` or one plain ``SELECT``, then
  ``ON CONFLICT ... DO NOTHING`` and ``RETURNING``.
- an *upsert* (``ON CONFLICT ... DO UPDATE``, ``ON DUPLICATE KEY UPDATE``, ``INSERT OR REPLACE``,
  ``REPLACE INTO``) only from rows of plain literals (``VALUES (1, 'x'), ...``, MySQL's ``SET``).
- ``CREATE [TEMP | UNLOGGED ...] TABLE [IF NOT EXISTS] t (...)`` or ``... AS SELECT``, ``CREATE
  [UNIQUE] INDEX``, ``CREATE SEQUENCE``; never ``OR REPLACE``, which drops what was there.
- ``ALTER TABLE t ADD ...`` of columns and constraints.
- ``WITH x AS (...)`` or ``EXPLAIN [ANALYZE]`` before any of them; a ``SELECT ... FOR UPDATE`` and
  a ``SELECT ... INTO t``.
"""

from clausewall.gateway.sql_expressions import (
    Tokens,
    closing,
    dotted,
    free_condition,
    label,
    literal,
    literal_row,
    name,
    pinned_condition,
    separated,
    symbol,
    too_deep,
    type_name,
    value,
    word,
    words,
)
from clausewall.gateway.sql_tokens import name_text

__all__ = ["unknown_shape"]

_TABLE_KINDS = ("GLOBAL", "LOCAL", "TEMP", "TEMPORARY", "UNLOGGED")
_READS = ("SELECT", "SHOW", "TABLE", "VALUES")
_WRITE_WORDS = (
    "ALTER", "CREATE", "DELETE", "INSERT", "INTO", "MERGE", "REPLACE", "UPDATE", "UPSERT",
)  # fmt: skip
_LOCKS = tuple(
    (*lock, *waiting)
    for lock in (("FOR", "UPDATE"), ("FOR", "NO", "KEY", "UPDATE"))
    for waiting in ((), ("NOWAIT",), ("SKIP", "LOCKED"))
)


def _free_value(tokens: Tokens, i: int) -> int | None:
    return value(tokens, i, free=True)


def _names(tokens: Tokens, i: int) -> int | None:
    """``(a, b)``."""
    end = separated(tokens, i + 1, name) if symbol(tokens, i, "(") else None
    return end + 1 if end is not None and symbol(tokens, end, ")") else None


def _row(tokens: Tokens, i: int) -> int | None:
    end = separated(tokens, i + 1, free_condition) if symbol(tokens, i, "(") else None
    return end + 1 if end is not None and symbol(tokens, end, ")") else None


def _alias(tokens: Tokens, i: int) -> int | None:
    """Past ``[AS] name`` if there is one."""
    if word(tokens, i, "AS"):
        return label(tokens, i + 1)
    return name(tokens, i) or i


def _target(tokens: Tokens, i: int) -> int | None:
    return dotted(tokens, i + 1 if word(tokens, i, "ONLY") else i)


def _assignment(tokens: Tokens, i: int) -> int | None:
    """``c = v`` or ``(a, b) = (1, 2)``."""
    end = _names(tokens, i) if symbol(tokens, i, "(") else dotted(tokens, i)
    if end is None or not symbol(tokens, end, "="):
        return None
    return _free_value(tokens, end + 1)


def _literal_assignment(tokens: Tokens, i: int) -> int | None:
    end = name(tokens, i)
    return literal(tokens, end + 1) if end is not None and symbol(tokens, end, "=") else None


def _selected(tokens: Tokens, i: int) -> int | None:
    """``*``, ``t.*`` or a value with an ``AS name``."""
    if symbol(tokens, i, "*"):
        return i + 1
    if name(tokens, i) and symbol(tokens, i + 1, ".") and symbol(tokens, i + 2, "*"):
        return i + 3
    end = free_condition(tokens, i)
    if end is not None and word(tokens, end, "AS"):
        return label(tokens, end + 1)
    return end


def _ordered(tokens: Tokens, i: int) -> int | None:
    end = _free_value(tokens, i)
    return end + 1 if end is not None and word(tokens, end, "ASC", "DESC") else end


def _order_and_limit(tokens: Tokens, i: int) -> int | None:
    end: int | None = i
    ordered = words(tokens, i, "ORDER", "BY")
    if ordered is not None:
        end = separated(tokens, ordered, _ordered)
    if end is not None and word(tokens, end, "LIMIT"):
        end = literal(tokens, end + 1)
    return end


def _returning(tokens: Tokens, i: int) -> int | None:
    return separated(tokens, i + 1, _selected) if word(tokens, i, "RETURNING") else i


def _source(tokens: Tokens, i: int) -> int | None:
    """A table or a parenthesized ``SELECT``, with its alias."""
    if symbol(tokens, i, "(") and word(tokens, i + 1, "SELECT"):
        end = closing(tokens, i)
    else:
        end = _target(tokens, i)
    return None if end is None else _alias(tokens, end)


def _joined(tokens: Tokens, i: int) -> int | None:
    """A source with its ``JOIN``s."""
    end = _source(tokens, i)
    while end is not None:
        start = end + 1 if word(tokens, end, "CROSS", "FULL", "INNER", "LEFT", "RIGHT") else end
        start = start + 1 if word(tokens, start, "OUTER") else start
        if not word(tokens, start, "JOIN"):
            return end if start == end else None
        end = _source(tokens, start + 1)
        if end is not None and word(tokens, end, "ON"):
            end = free_condition(tokens, end + 1)
        elif end is not None and word(tokens, end, "USING"):
            end = _names(tokens, end + 1)
    return None


def _select(tokens: Tokens, i: int) -> int | None:
    """One plain ``SELECT`` (no ``UNION``), with an optional ``INTO t``."""
    if not word(tokens, i, "SELECT"):
        return None
    end = separated(tokens, i + 2 if word(tokens, i + 1, "DISTINCT") else i + 1, _selected)
    if end is not None and word(tokens, end, "INTO"):
        end = dotted(tokens, end + 1)
    if end is not None and word(tokens, end, "FROM"):
        end = separated(tokens, end + 1, _joined)
    if end is not None and word(tokens, end, "WHERE"):
        end = free_condition(tokens, end + 1)
    if end is not None and words(tokens, end, "GROUP", "BY"):
        end = separated(tokens, end + 2, _free_value)
        if end is not None and word(tokens, end, "HAVING"):
            end = free_condition(tokens, end + 1)
    return None if end is None else _order_and_limit(tokens, end)


def _where_and_tail(tokens: Tokens, i: int) -> int | None:
    """A ``WHERE`` that pins its rows, and what may follow it."""
    if not word(tokens, i, "WHERE"):
        return None
    end = pinned_condition(tokens, i + 1)
    end = None if end is None else _order_and_limit(tokens, end)
    return None if end is None else _returning(tokens, end)


def _delete(tokens: Tokens, i: int) -> int | None:
    end = _target(tokens, i + 2) if words(tokens, i, "DELETE", "FROM") else None
    end = None if end is None else _alias(tokens, end)
    return None if end is None else _where_and_tail(tokens, end)


def _update(tokens: Tokens, i: int) -> int | None:
    end = _target(tokens, i + 1)
    end = None if end is None else _alias(tokens, end)
    if end is None or not word(tokens, end, "SET"):
        return None
    end = separated(tokens, end + 1, _assignment)
    return None if end is None else _where_and_tail(tokens, end)


def _insert_target(tokens: Tokens, i: int) -> int | None:
    """``INTO t [AS a] [(c, ...)] [OVERRIDING SYSTEM | USER VALUE]``."""
    end = dotted(tokens, i + 1) if word(tokens, i, "INTO") else None
    if end is not None and word(tokens, end, "AS"):
        end = label(tokens, end + 1)  # a name whatever it spells: AS value is not VALUES
    if end is not None and symbol(tokens, end, "("):
        end = _names(tokens, end)
    if end is None or not word(tokens, end, "OVERRIDING"):
        return end
    return (
        end + 3
        if word(tokens, end + 1, "SYSTEM", "USER") and word(tokens, end + 2, "VALUE")
        else None
    )


def _added_rows(tokens: Tokens, i: int) -> int | None:
    """The rows of an ``INSERT`` that rewrites none."""
    if word(tokens, i, "VALUES"):
        return separated(tokens, i + 1, _row)
    if word(tokens, i, "SET"):
        return separated(tokens, i + 1, _assignment)
    return words(tokens, i, "DEFAULT", "VALUES") or _select(tokens, i)


def _literal_rows(tokens: Tokens, i: int) -> int | None:
    """The rows of an upsert: literals only, so it reaches no more rows than it lists."""
    if word(tokens, i, "VALUES"):
        return separated(tokens, i + 1, literal_row)
    return separated(tokens, i + 1, _literal_assignment) if word(tokens, i, "SET") else None


def _on_conflict(tokens: Tokens, i: int) -> int | None:
    """Past ``ON CONFLICT [(c, ...) | ON CONSTRAINT name]``."""
    end = words(tokens, i, "ON", "CONFLICT")
    if end is not None and symbol(tokens, end, "("):
        return _names(tokens, end)
    if end is not None and words(tokens, end, "ON", "CONSTRAINT"):
        return name(tokens, end + 2)
    return end


def _rewrite(tokens: Tokens, i: int) -> int | None:
    """``ON CONFLICT ... DO UPDATE SET ... [WHERE ...]`` or ``ON DUPLICATE KEY UPDATE ...``, after
    an optional MySQL row alias (``AS new``)."""
    start = label(tokens, i + 1) if word(tokens, i, "AS") else i
    if start is None:
        return None
    duplicate = words(tokens, start, "ON", "DUPLICATE", "KEY", "UPDATE")
    if duplicate is not None:
        return separated(tokens, duplicate, _assignment)
    conflict = _on_conflict(tokens, start)
    update = None if conflict is None else words(tokens, conflict, "DO", "UPDATE", "SET")
    end = None if update is None else separated(tokens, update, _assignment)
    if end is not None and word(tokens, end, "WHERE"):
        return free_condition(tokens, end + 1)
    return end


def _insert(tokens: Tokens, i: int) -> int | None:
    start, replaces = i + 1, words(tokens, i + 1, "OR", "REPLACE")
    if word(tokens, start, "IGNORE"):
        start += 1
    else:
        start = replaces or words(tokens, start, "OR", "IGNORE") or start
    rows = _insert_target(tokens, start)
    if rows is None:
        return None
    literals = _literal_rows(tokens, rows)
    if replaces:
        return None if literals is None else _returning(tokens, literals)
    rewritten = None if literals is None else _rewrite(tokens, literals)
    if rewritten is not None:
        return _returning(tokens, rewritten)
    end = _added_rows(tokens, rows)
    if end is None:
        return None
    conflict = _on_conflict(tokens, end)
    end = end if conflict is None else words(tokens, conflict, "DO", "NOTHING")
    return None if end is None else _returning(tokens, end)


def _replace(tokens: Tokens, i: int) -> int | None:
    rows = _insert_target(tokens, i + 1)
    return None if rows is None else _literal_rows(tokens, rows)


def _if_not_exists(tokens: Tokens, i: int) -> int:
    return words(tokens, i, "IF", "NOT", "EXISTS") or i


def _create_index(tokens: Tokens, i: int) -> int | None:
    """After ``INDEX``: ``[CONCURRENTLY] [IF NOT EXISTS] [name] ON t [USING m] (...) [INCLUDE (...)]
    [WHERE ...]``."""
    i = _if_not_exists(tokens, i + 1 if word(tokens, i, "CONCURRENTLY") else i)
    i = dotted(tokens, i) or i
    end = _target(tokens, i + 1) if word(tokens, i, "ON") else None
    if end is not None and word(tokens, end, "USING"):
        end = name(tokens, end + 1)
    end = None if end is None else closing(tokens, end)
    if end is not None and word(tokens, end, "INCLUDE"):
        end = _names(tokens, end + 1)
    if end is not None and word(tokens, end, "WHERE"):
        return free_condition(tokens, end + 1)
    return end


def _create_sequence(tokens: Tokens, i: int) -> int | None:
    end = dotted(tokens, _if_not_exists(tokens, i))
    while end is not None and word(tokens, end, "INCREMENT", "START"):
        end = literal(tokens, end + 2 if word(tokens, end + 1, "BY", "WITH") else end + 1)
    return end


def _create(tokens: Tokens, i: int) -> int | None:
    i += 1
    unique = word(tokens, i, "UNIQUE")
    if word(tokens, i + 1 if unique else i, "INDEX"):
        return _create_index(tokens, i + 2 if unique else i + 1)
    while word(tokens, i, *_TABLE_KINDS):
        i += 1
    if word(tokens, i, "SEQUENCE"):
        return _create_sequence(tokens, i + 1)
    end = dotted(tokens, _if_not_exists(tokens, i + 1)) if word(tokens, i, "TABLE") else None
    if end is None:
        return None
    return _select(tokens, end + 1) if word(tokens, end, "AS") else closing(tokens, end)


def _references(tokens: Tokens, i: int) -> int | None:
    end = dotted(tokens, i + 1) if word(tokens, i, "REFERENCES") else None
    return _names(tokens, end) if end is not None and symbol(tokens, end, "(") else end


def _constraint(tokens: Tokens, i: int) -> int | None:
    """A table constraint: ``CHECK (...)``, ``UNIQUE (...)``, ``PRIMARY KEY (...)``, ``FOREIGN KEY
    (...) REFERENCES u (...)``."""
    if word(tokens, i, "CHECK"):
        return closing(tokens, i + 1)
    if word(tokens, i, "UNIQUE"):
        return _names(tokens, i + 1)
    if words(tokens, i, "PRIMARY", "KEY"):
        return _names(tokens, i + 2)
    end = _names(tokens, i + 2) if words(tokens, i, "FOREIGN", "KEY") else None
    return None if end is None else _references(tokens, end)


def _column_constraints(tokens: Tokens, i: int) -> int | None:
    end: int | None = i
    while end is not None:
        if word(tokens, end, "NULL", "UNIQUE"):
            end += 1
        elif words(tokens, end, "NOT", "NULL") or words(tokens, end, "PRIMARY", "KEY"):
            end += 2
        elif word(tokens, end, "DEFAULT"):
            end = _free_value(tokens, end + 1)
        elif word(tokens, end, "CHECK"):
            end = closing(tokens, end + 1)
        elif word(tokens, end, "REFERENCES"):
            end = _references(tokens, end)
        else:
            return end
    return None


def _added(tokens: Tokens, i: int) -> int | None:
    """One ``ADD`` action: a constraint, or a column with its type and constraints."""
    if not word(tokens, i, "ADD"):
        return None
    i += 1
    if word(tokens, i, "CONSTRAINT"):
        named = name(tokens, i + 1)
        return None if named is None else _constraint(tokens, named)
    if word(tokens, i, "CHECK", "FOREIGN", "PRIMARY", "UNIQUE"):
        return _constraint(tokens, i)
    column = name(tokens, _if_not_exists(tokens, i + 1 if word(tokens, i, "COLUMN") else i))
    end = None if column is None else type_name(tokens, column)
    return None if end is None else _column_constraints(tokens, end)


def _alter(tokens: Tokens, i: int) -> int | None:
    start = words(tokens, i, "ALTER", "TABLE")
    if start is None:
        return None
    end = _target(tokens, words(tokens, start, "IF", "EXISTS") or start)
    if end is not None and symbol(tokens, end, "*"):
        end += 1
    return None if end is None else separated(tokens, end, _added)


def _read(tokens: Tokens, i: int) -> int | None:
    """A read that holds a write keyword: ``SELECT ... INTO t``, or any read whose only write
    keyword is the ``UPDATE`` of a closing ``FOR [NO KEY] UPDATE [NOWAIT | SKIP LOCKED]``."""
    for lock in _LOCKS:
        start = len(tokens) - len(lock)
        if start > i and words(tokens, start, *lock):
            others = any(word(tokens, j, *_WRITE_WORDS) for j in range(i, start))
            return None if others else len(tokens)
    return _select(tokens, i)


_STATEMENTS = {
    "ALTER": _alter,
    "CREATE": _create,
    "DELETE": _delete,
    "INSERT": _insert,
    "REPLACE": _replace,
    "UPDATE": _update,
    **dict.fromkeys(_READS, _read),
}


def _with(tokens: Tokens, i: int) -> tuple[int, frozenset[str]] | None:
    """Past ``WITH x [(a, b)] AS (...), ...``, and the names it defines."""
    defined: frozenset[str] = frozenset()
    if not word(tokens, i, "WITH"):
        return i, defined
    while True:
        end = name(tokens, i + 1)
        if end is None:
            return None
        defined |= {name_text(tokens[i + 1]) or ""}
        if symbol(tokens, end, "("):
            end = _names(tokens, end)
        end = closing(tokens, end + 1) if end is not None and word(tokens, end, "AS") else None
        if end is None:
            return None
        if not symbol(tokens, end, ","):
            return end, defined
        i = end


def _writes_through(tokens: Tokens, i: int, defined: frozenset[str]) -> bool:
    """Whether the ``DELETE`` / ``UPDATE`` at ``i`` writes through a name its ``WITH`` defines."""
    target = i + 2 if word(tokens, i, "DELETE") else i + 1
    target = target + 1 if word(tokens, target, "ONLY") else target
    return target < len(tokens) and name_text(tokens[target]) in defined


def unknown_shape(tokens: Tokens) -> str | None:
    """Why a statement holding a write keyword is not one of the known shapes, or ``None``."""
    start = 0
    if word(tokens, 0, "EXPLAIN"):
        start = 2 if word(tokens, 1, "ANALYZE") else 1
    unknown = f"{tokens[0].text} of a shape the reader does not know"
    prefixed = None if too_deep(tokens) else _with(tokens, start)
    if prefixed is None or prefixed[0] >= len(tokens):
        return unknown
    i, defined = prefixed
    statement = _STATEMENTS.get(tokens[i].text) if tokens[i].kind == "word" else None
    if statement is None or statement(tokens, i) != len(tokens):
        return unknown
    if word(tokens, i, "DELETE", "UPDATE") and _writes_through(tokens, i, defined):
        return f"{tokens[i].text} through a name its own WITH defines"
    return None
