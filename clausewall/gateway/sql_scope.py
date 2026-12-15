"""Writes that may reach every row, read conservatively (``clausewall.gateway.sql_reading``,
docs/CONTRACTS.md 6.1, residual R5). ``mass_write`` says why a statement is evaluated as
``drop_database``, or ``None``. A ``DELETE`` or ``UPDATE`` is destructive *unless* its ``WHERE``
provably pins the rows it touches to literal values (``WHERE id > 0`` and ``WHERE id = id + 0``
reach every row, so they are not plain writes):

- a ``DELETE`` or ``UPDATE`` with no ``WHERE`` at its own nesting level (a ``WHERE`` inside a
  subquery or after a data-modifying CTE does not count; ``FOR UPDATE``, ``ON UPDATE``, ``ON
  CONFLICT ... DO UPDATE``, ``WHEN MATCHED THEN UPDATE`` are not statements);
- a ``DELETE`` or ``UPDATE`` that joins another table at its own level (``DELETE ... USING``,
  ``UPDATE ... FROM``, a ``JOIN``, ``UPDATE a, b``, ``DELETE a FROM a ...``): the rows it touches
  depend on the join, not on its own columns;
- a ``DELETE`` or ``UPDATE`` whose ``WHERE`` does not pin rows to literal values. It pins them
  only if, outside parentheses, it has no ``OR``, ``XOR`` or ``|`` (MySQL's ``||``) and one of its
  ``AND``-ed parts is exactly
  ``<column> = <literal>``, ``<literal> = <column>`` or ``<column> IN (<literal>, ...)``, with a
  literal a number (``7``, ``-7``, ``9.99``) or a ``'string'``; a column a plain or qualified
  name, not ``current_user``, ``current_date``, ``utc_date`` and the like (a value the same
  for every row), nor a system column (``tableoid``, ``xmin``, ``xmax``, ``cmin``, ``cmax``,
  ``ctid``, qualified or quoted: ``tableoid`` is one value for the whole table), nor a lone
  ``"quoted"`` name (MySQL reads it as a string, so ``"a" = 'a'`` holds for every row).
  Anything else is not a pin: ``id > 0``, ``id <> 0``, ``BETWEEN``, ``LIKE``, ``IS NOT NULL``,
  a function, a subquery, ``EXISTS``, ``id = id + 0``, ``1 = 1``, a boolean, ``NULL``. The other
  ``AND``-ed parts may be anything: they can only narrow the rows further;
- an ``INSERT`` whose rows come from a query (``SELECT``, ``TABLE``, ``WITH``, a parenthesized
  query: anything but literal ``VALUES``, ``DEFAULT VALUES`` or MySQL's ``SET``) and that rewrites
  the rows they collide with (``ON CONFLICT ... DO UPDATE``, ``ON DUPLICATE KEY UPDATE``,
  ``INSERT OR REPLACE``), and a ``REPLACE`` whose rows come from a query: ``INSERT INTO orders
  SELECT id, 0 FROM orders ON CONFLICT (id) DO UPDATE SET total = EXCLUDED.total`` and ``REPLACE
  INTO orders SELECT * FROM orders`` rewrite every row. With literal ``VALUES`` (an honest
  upsert, ``REPLACE INTO t VALUES (...)``) it touches only the rows whose keys it lists, as a
  pinned ``UPDATE`` does; a ``REPLACE`` deletes those rows first, so an ``ON DELETE CASCADE``
  reaches their children (stated limit);
- any ``MERGE`` at the statement's own level, its ``WHEN`` branches unread: ``ON true WHEN
  MATCHED THEN UPDATE`` writes every row, and an ``INSERT``-only ``MERGE`` is not let through
  either (telling its branches apart needs a parser; ``INSERT ... ON CONFLICT`` is the plain
  write for it);
- an ``INSERT``, ``UPDATE``, ``DELETE`` or ``MERGE`` inside parentheses (a data-modifying
  ``WITH d AS (DELETE ...)`` or a subquery), which runs whatever the outer statement says.

A pin bounds the rows to those holding that value, not to one row: ``WHERE tenant = 'acme'``
may still match most of the table (stated limit, docs/LIMITATIONS.md).
"""

from clausewall.gateway.sql_tokens import Token, name_text

__all__ = ["mass_write"]

_NOT_A_STATEMENT = frozenset({"FOR", "KEY", "ON", "DO", "THEN"})  # FOR [NO KEY] UPDATE, ON DELETE
_NESTED_WRITES = frozenset({"INSERT", "UPDATE", "DELETE", "MERGE"})
_PREDICATE_END = frozenset({"RETURNING", "ORDER", "LIMIT"})
# Words that bring another table into a DELETE / UPDATE at its own level.
_JOINS = {"DELETE": frozenset({"USING", "JOIN"}), "UPDATE": frozenset({"FROM", "JOIN"})}
# Words that read like a column but are one value for every row (SQL standard, PostgreSQL,
# MySQL's UTC_*, Oracle's SYSDATE / UID ...).
_ROW_CONSTANTS = frozenset(
    {
        "CURRENT_CATALOG", "CURRENT_DATE", "CURRENT_PATH", "CURRENT_ROLE", "CURRENT_SCHEMA",
        "CURRENT_TIME", "CURRENT_TIMESTAMP", "CURRENT_USER", "DBTIMEZONE", "DEFAULT", "FALSE",
        "LOCALTIME", "LOCALTIMESTAMP", "NOT", "NULL", "SESSIONTIMEZONE", "SESSION_USER",
        "SYSDATE", "SYSTEM_USER", "SYSTIMESTAMP", "TRUE", "UID", "USER", "UTC_DATE", "UTC_TIME",
        "UTC_TIMESTAMP", "VALUE",
    }
)  # fmt: skip
# PostgreSQL system columns: in every table, qualified or quoted, and the same value in every row
# of it (tableoid) or in every row one transaction wrote (xmin, xmax, cmin, cmax); ctid is
# per-row but moves on every update, so it is no pin either.
_SYSTEM_COLUMNS = frozenset({"tableoid", "xmin", "xmax", "cmin", "cmax", "ctid"})
# INSERT / REPLACE: the words that start its rows from literals, and those that start a query.
_ROWS_FROM_VALUES = frozenset({"VALUES", "VALUE", "DEFAULT", "SET"})
_ROWS_FROM_QUERY = frozenset({"SELECT", "TABLE", "WITH", "VALUES"})


def _where_clause(tokens: list[Token], index: int) -> bool:
    """Whether ``tokens[index]`` is the keyword WHERE in clause position: not a name after
    ``AS`` or after a dot ("RETURNING id AS where", "t.where"; a quoted "where" is a name
    token already)."""
    token = tokens[index]
    if token.kind != "word" or token.text != "WHERE":
        return False
    before = tokens[index - 1] if index > 0 else None
    return before is None or before.text not in ("AS", ".")


def _where_index(tokens: list[Token], index: int) -> int | None:
    """The WHERE of the statement word at ``index``, at its depth before the parenthesis that
    encloses it closes (or the statement ends)."""
    depth = tokens[index].depth
    for offset in range(index + 1, len(tokens)):
        later = tokens[offset]
        if later.depth < depth:
            return None
        if later.depth == depth and _where_clause(tokens, offset):
            return offset
    return None


def _predicate(tokens: list[Token], where: int) -> list[Token]:
    depth = tokens[where].depth
    found: list[Token] = []
    for token in tokens[where + 1 :]:
        if token.depth < depth or (token.depth == depth and token.text in _PREDICATE_END):
            break
        found.append(token)
    return found


def _strip_parens(part: list[Token]) -> list[Token]:
    while (
        len(part) >= 2
        and part[0].text == "("
        and part[-1].text == ")"
        and part[-1].depth == part[0].depth
        and all(t.depth > part[0].depth for t in part[1:-1])
    ):
        part = part[1:-1]
    return part


def _disjunction(token: Token, base: int) -> bool:
    """A token outside parentheses that may join alternatives, so the rows it matches are no
    longer bounded by one ``AND``-ed part: ``OR``, MySQL's ``XOR`` (``id = 7 AND 0 XOR 1`` reads
    ``(id = 7 AND 0) XOR 1``, every row) and any ``|`` (MySQL's ``||`` is ``OR``; a lone ``|``
    is a bitwise or). It fails closed: ``||`` as PostgreSQL's concatenation is refused too."""
    if token.depth != base:
        return False
    if token.kind == "word":
        return token.text in ("OR", "XOR")
    return token.kind == "symbol" and token.text == "|"


def _conjuncts(part: list[Token]) -> list[list[Token]] | None:
    """The ``AND``-ed parts of ``part`` outside parentheses (the ``AND`` of a ``BETWEEN`` does not
    split), or ``None`` if an ``OR``, ``XOR`` or ``|`` stands outside parentheses."""
    base = min(t.depth for t in part)
    pieces: list[list[Token]] = [[]]
    between = False
    for token in part:
        if _disjunction(token, base):
            return None
        at_base = token.kind == "word" and token.depth == base
        if at_base and token.text == "AND" and not between:
            pieces.append([])
            continue
        if at_base and token.text in ("BETWEEN", "AND"):
            between = token.text == "BETWEEN"
        pieces[-1].append(token)
    return pieces


def _column(part: list[Token]) -> bool:
    """A column reference ``a`` / ``t.a`` / ``"t"."a"``, not a word that is one value for every
    row (``current_user``) or a number."""
    if not part or len(part) % 2 == 0 or any(d.text != "." for d in part[1::2]):
        return False
    names = part[::2]
    if any(name_text(n) is None or n.text[0].isdigit() for n in names):
        return False
    if name_text(names[-1]) in _SYSTEM_COLUMNS:
        return False
    if len(names) == 1 and names[0].kind == "quoted":
        return False  # MySQL reads a lone "x" as a string: "x" = 'x' holds for every row
    return not (len(names) == 1 and names[0].kind == "word" and names[0].text in _ROW_CONSTANTS)


def _literal_length(part: list[Token]) -> int:
    """How many tokens at the start of ``part`` spell one literal: ``'string'``, ``7``, ``-7``,
    ``9.99`` (0 if none)."""
    if part and part[0].kind == "quoted" and part[0].text.startswith("'"):
        return 1
    sign = 1 if part and part[0].text == "-" else 0
    if len(part) <= sign or not (part[sign].kind == "word" and part[sign].text.isdigit()):
        return 0
    rest = part[sign + 1 :]
    fraction = len(rest) >= 2 and rest[0].text == "." and rest[1].text.isdigit()
    return sign + (3 if fraction else 1)


def _literal(part: list[Token]) -> bool:
    return bool(part) and _literal_length(part) == len(part)


def _literal_list(part: list[Token]) -> bool:
    """``( <literal>, <literal> ... )``."""
    if len(part) < 3 or part[0].text != "(" or part[-1].text != ")":
        return False
    inner = part[1:-1]
    while inner:
        length = _literal_length(inner)
        if length == 0:
            return False
        inner = inner[length:]
        if inner and (inner[0].text != "," or len(inner) == 1):
            return False
        inner = inner[1:]
    return True


def _pins(part: list[Token]) -> bool:
    """``<column> = <literal>``, ``<literal> = <column>`` or ``<column> IN (<literal>, ...)``,
    exactly."""
    part = _strip_parens(part)
    equals = [i for i, t in enumerate(part) if t.kind == "symbol" and t.text == "="]
    if len(equals) == 1:
        left, right = part[: equals[0]], part[equals[0] + 1 :]
        return (_column(left) and _literal(right)) or (_literal(left) and _column(right))
    words = [i for i, t in enumerate(part) if t.kind == "word" and t.text == "IN"]
    return len(words) == 1 and _column(part[: words[0]]) and _literal_list(part[words[0] + 1 :])


def _pinned(predicate: list[Token]) -> bool:
    """Whether the WHERE pins the rows it matches to literal values (module docstring)."""
    predicate = _strip_parens(predicate)
    conjuncts = _conjuncts(predicate) if predicate else None
    return conjuncts is not None and any(_pins(c) for c in conjuncts if c)


def _joins_another_table(tokens: list[Token], index: int, where: int, verb: str) -> bool:
    """A join word, a second ``FROM`` (``DELETE a FROM a ...``), or a comma among the tables (in
    an UPDATE, before ``SET``) between the statement word and its WHERE, at its own level."""
    depth = tokens[index].depth
    level = [t for t in tokens[index + 1 : where] if t.depth == depth]
    if any(t.kind == "word" and t.text in _JOINS[verb] for t in level):
        return True
    if verb == "DELETE":
        froms = sum(t.kind == "word" and t.text == "FROM" for t in level)
        return (
            froms > 1
            or (bool(level) and level[0].text != "FROM")
            or any(t.text == "," for t in level)
        )
    tables = next((i for i, t in enumerate(level) if t.kind == "word" and t.text == "SET"), 0)
    return any(t.text == "," for t in level[:tables])


def _statement_word(tokens: list[Token], index: int, word: str) -> bool:
    token = tokens[index]
    if token.kind != "word" or token.text != word:
        return False
    return index == 0 or tokens[index - 1].text not in _NOT_A_STATEMENT


def _unpinned(tokens: list[Token], index: int, verb: str) -> str | None:
    """Why the DELETE / UPDATE at ``index`` may reach every row, or ``None``."""
    where = _where_index(tokens, index)
    if where is None:
        return f"{verb} with no WHERE"
    if _joins_another_table(tokens, index, where, verb):
        return f"{verb} joining another table"
    if not _pinned(_predicate(tokens, where)):
        return f"{verb} whose WHERE does not pin rows to literal values"
    return None


def _rows_from_query(tokens: list[Token], index: int) -> bool:
    """Whether the INSERT / REPLACE at ``index`` takes its rows from a query (``SELECT``,
    ``TABLE``, ``WITH``, a parenthesized query) rather than from literal ``VALUES`` / ``DEFAULT
    VALUES`` / MySQL's ``SET``; what it cannot tell counts as a query."""
    depth = tokens[index].depth
    for offset in range(index + 1, len(tokens)):
        token = tokens[offset]
        if token.depth != depth:
            continue
        if token.kind == "symbol" and token.text == "(":
            following = tokens[offset + 1] if offset + 1 < len(tokens) else None
            if following is not None and following.text in _ROWS_FROM_QUERY:
                return True
        if token.kind != "word":
            continue
        if token.text in _ROWS_FROM_VALUES and tokens[offset - 1].text not in ("SYSTEM", "USER"):
            return False  # OVERRIDING SYSTEM VALUE / OVERRIDING USER VALUE is not the rows
        if token.text in _ROWS_FROM_QUERY:
            return True
    return True


def _upsert_from_query(tokens: list[Token]) -> str | None:
    """An INSERT at the statement's own level that takes its rows from a query and rewrites the
    rows they collide with (``ON CONFLICT ... DO UPDATE``, ``ON DUPLICATE KEY UPDATE``, SQLite's
    ``INSERT OR REPLACE``), or a ``REPLACE`` that does: ``INSERT INTO orders SELECT id, 0 FROM
    orders ON CONFLICT (id) DO UPDATE SET total = EXCLUDED.total`` rewrites every row."""
    for index, token in enumerate(tokens):
        if token.depth != 0 or token.kind != "word":
            continue
        before = tokens[index - 1].text if index > 0 else ""
        following = tokens[index + 1].text if index + 1 < len(tokens) else ""
        if token.text == "REPLACE" and before != "OR" and following != "(":
            if _rows_from_query(tokens, index):
                return "REPLACE whose rows come from a query"
        elif token.text == "INSERT" and _statement_word(tokens, index, "INSERT"):
            level = [t.text for t in tokens[index + 1 :] if t.depth == 0 and t.kind == "word"]
            rewrites = "UPDATE" in level or level[:2] == ["OR", "REPLACE"]
            if rewrites and _rows_from_query(tokens, index):
                return "INSERT whose rows come from a query, rewriting the rows they collide with"
    return None


def mass_write(tokens: list[Token]) -> str | None:
    """Why the statement may write every row, or nests a write (module docstring); ``None``."""
    if any(t.depth == 0 and _statement_word(tokens, i, "MERGE") for i, t in enumerate(tokens)):
        return "MERGE, which can touch many rows"
    upsert = _upsert_from_query(tokens)
    if upsert is not None:
        return upsert
    for verb in ("DELETE", "UPDATE"):
        for index in range(len(tokens)):
            if verb == "DELETE" and not (
                tokens[index].kind == "word" and tokens[index].text == verb
            ):
                continue  # every DELETE word counts, as before (ON DELETE included)
            if verb == "UPDATE" and not _statement_word(tokens, index, verb):
                continue
            because = _unpinned(tokens, index, verb)
            if because is not None:
                return because
    for index, token in enumerate(tokens):
        if (
            token.depth > 0
            and token.text in _NESTED_WRITES
            and _statement_word(tokens, index, token.text)
        ):
            return f"{token.text} inside parentheses (a data-modifying WITH or subquery)"
    return None
