"""The known-good grammar for names, literals, values and conditions in a write
(``clausewall.gateway.sql_reading``, docs/CONTRACTS.md 6.1, residual R5). It answers "is this text
exactly one of the shapes we know?", never "does this text look dangerous?": whatever it does not
recognize does not match, and the statement is then evaluated as ``drop_database``.

``pins_rows`` reads a whole ``WHERE``. It must be terms joined by ``AND`` and nothing else, each
term one comparison of two values, ``[NOT] LIKE``, ``[NOT] IN (...)``, ``[NOT] BETWEEN a AND b``,
``IS [NOT] NULL/TRUE/FALSE``, a lone value, any of these after ``NOT``, or such a condition in
parentheses; and at least one term must be a *pin*: exactly ``<column> = <literal>``, ``<literal> =
<column>`` or ``<column> IN (<literal>, ...)``. Every token of the ``WHERE`` is accounted for, so a
construct with its own ``AND`` (``CASE ... END``), an operator that binds looser than ``AND`` in
some database (``OR``, MySQL's ``XOR`` and ``||``) or one nobody thought of cannot hide next to a
pin: it is simply not in the grammar. Alternatives may stand inside parentheses, where they can
only narrow the pinned rows further. Not in it, so never a plain write: ``CASE``, a subquery,
``COLLATE``, a function not in ``VETTED_FUNCTIONS``, prefixed strings (``E'..'``).

A pin's literal is a number (``7``, ``-7``, ``9.99``) or a ``'string'``, but not zero: MySQL turns
a text column into a number to compare it, so ``status = 0`` holds for every row whose status is
a word (for the same reason an ``IN`` list is all numbers or all strings). Its column is a plain
or qualified name that can differ from row to row (``_ROW_CONSTANTS``, ``_SAME_IN_EVERY_ROW``) and
not a lone ``"quoted"`` name, which MySQL reads as a string.

Every function takes the tokens and an index and returns the index just past what it matched, or
``None``. ``free`` marks places that cannot change *which* rows are written (the values of ``SET``
and ``VALUES``, the query an ``INSERT`` adds rows from): there a ``CASE``, a parenthesized subquery,
``||`` and any function name are read too (``sql_calls`` vets the names).
"""

from collections.abc import Callable, Sequence

from clausewall.gateway.sql_calls import VETTED_FUNCTIONS
from clausewall.gateway.sql_tokens import Token, name_text

__all__ = [
    "Tokens", "closing", "dotted", "free_condition", "label", "literal", "literal_row", "name",
    "pinned_condition", "pins_rows",
    "separated", "symbol", "too_deep", "type_name", "value", "word", "words",
]  # fmt: skip

type Tokens = Sequence[Token]
type Parser = Callable[[Tokens, int], int | None]

_MAX_DEPTH = 32  # nested parentheses or CASEs; deeper is not a shape we know
# Words that are never read as a name, so a clause or a second statement cannot pass for an alias.
_RESERVED = frozenset(
    {
        "ALL", "ALTER", "AND", "AS", "BETWEEN", "BY", "CASE", "COLLATE",
        "CREATE", "CROSS", "DBCC", "DELETE", "DENY", "DISTINCT", "DROP", "ELSE", "END", "ESCAPE",
        "EXCEPT", "EXEC", "EXECUTE", "EXISTS", "FETCH", "FOR", "FROM", "FULL", "GRANT", "GROUP",
        "HAVING", "ILIKE", "IN", "INNER", "INSERT", "INTERSECT", "INTO", "IS", "JOIN", "KILL",
        "LATERAL", "LEFT", "LIKE", "LIMIT", "MERGE", "MINUS", "NATURAL", "NOT", "OFFSET", "ON",
        "OR", "ORDER", "OUTER", "PARTITION", "RECONFIGURE", "REPLACE", "RESTORE", "RETURNING",
        "REVOKE", "RIGHT", "SELECT", "SET", "SHUTDOWN", "TABLE", "THEN", "TRUNCATE", "UNION",
        "UPDATE", "USING", "VALUES", "WHEN", "WHERE", "WINDOW", "WITH", "XOR",
    }
)  # fmt: skip
# Words that read like a column but are one value for every row (SQL standard, PostgreSQL,
# MySQL's UTC_*, Oracle's SYSDATE / UID, Firebird's and DB2's CURRENT_* ...).
_ROW_CONSTANTS = frozenset(
    {
        "CURRENT_CATALOG", "CURRENT_CONNECTION", "CURRENT_DATE", "CURRENT_PATH", "CURRENT_ROLE",
        "CURRENT_SCHEMA", "CURRENT_SERVER", "CURRENT_SQLID", "CURRENT_TIME", "CURRENT_TIMESTAMP",
        "CURRENT_TIMEZONE", "CURRENT_TRANSACTION", "CURRENT_USER", "DBTIMEZONE", "DEFAULT",
        "FALSE", "LOCALTIME", "LOCALTIMESTAMP", "NULL", "SESSIONTIMEZONE", "SESSION_USER",
        "SYSDATE", "SYSTEM_USER", "SYSTIMESTAMP", "TODAY", "TRUE", "UID", "USER", "UTC_DATE",
        "UTC_TIME", "UTC_TIMESTAMP", "VALUE",
    }
)  # fmt: skip
# Names that are the same in many or all rows even when qualified or quoted. PostgreSQL's system
# columns: tableoid is one value for the table, xmin, xmax, cmin and cmax one per transaction, and
# ctid moves on every update. Oracle's ora_rowscn is one per block, and BigQuery's and Hive's file
# and partition columns one per file or partition. num_nulls / num_nonnulls are PostgreSQL
# functions that "orders.num_nulls" calls on the whole row.
_SAME_IN_EVERY_ROW = frozenset(
    {
        "_partitiondate", "_partitiontime", "_table_suffix", "cmax", "cmin", "ctid",
        "input__file__name", "num_nonnulls", "num_nulls", "ora_rowscn", "tableoid", "xmax", "xmin",
    }
)  # fmt: skip
# The longest number a pin may spell: MySQL keeps 30 decimals, so a longer one may round to zero.
_MAX_PIN_DIGITS = 30
_TYPED_LITERALS = frozenset({"DATE", "INTERVAL", "TIME", "TIMESTAMP"})  # DATE '2026-12-01'
_COMPARISONS = frozenset({"=", "<", ">", "<=", ">=", "<>", "!="})
_LITERAL_WORDS = ("CURRENT_DATE", "CURRENT_TIMESTAMP", "DEFAULT", "FALSE", "NULL", "TRUE")


def word(tokens: Tokens, i: int, *texts: str) -> bool:
    """Whether token ``i`` is one of these keywords (never a quoted token)."""
    return i < len(tokens) and tokens[i].kind == "word" and tokens[i].text in texts


def symbol(tokens: Tokens, i: int, text: str) -> bool:
    return i < len(tokens) and tokens[i].kind == "symbol" and tokens[i].text == text


def words(tokens: Tokens, i: int, *texts: str) -> int | None:
    """Past exactly these keywords, in this order."""
    matched = all(word(tokens, i + offset, text) for offset, text in enumerate(texts))
    return i + len(texts) if matched else None


def too_deep(tokens: Tokens) -> bool:
    """More nesting than the recursive reader follows; such a statement is not a known shape."""
    cases = sum(t.kind == "word" and t.text == "CASE" for t in tokens)
    return cases > _MAX_DEPTH or any(t.depth > _MAX_DEPTH for t in tokens)


def separated(tokens: Tokens, i: int, item: Parser) -> int | None:
    """``item, item ...``, at least one."""
    end = item(tokens, i)
    while end is not None and symbol(tokens, end, ","):
        end = item(tokens, end + 1)
    return end


def closing(tokens: Tokens, i: int) -> int | None:
    """Past the ``)`` that closes the ``(`` at ``i``, whatever stands between."""
    if not symbol(tokens, i, "("):
        return None
    depth = tokens[i].depth
    for j in range(i + 1, len(tokens)):
        if tokens[j].depth == depth and symbol(tokens, j, ")"):
            return j + 1
    return None


def label(tokens: Tokens, i: int) -> int | None:
    """Any name in a place only a name can stand (after ``AS`` or a dot): ``where`` included."""
    if i >= len(tokens) or name_text(tokens[i]) is None or tokens[i].text[0].isdigit():
        return None
    return i + 1


def name(tokens: Tokens, i: int) -> int | None:
    """A ``"quoted"`` name, or a word that is not a keyword or a number."""
    if i < len(tokens) and tokens[i].kind == "word" and tokens[i].text in _RESERVED:
        return None
    return label(tokens, i)


def dotted(tokens: Tokens, i: int) -> int | None:
    """``a``, ``t.a``, ``"s"."t"."a"``."""
    end = name(tokens, i)
    while end is not None and symbol(tokens, end, "."):
        end = label(tokens, end + 1)
    return end


def _string(tokens: Tokens, i: int) -> bool:
    return i < len(tokens) and tokens[i].kind == "quoted" and tokens[i].text.startswith("'")


def literal(tokens: Tokens, i: int) -> int | None:
    """``'string'``, ``7``, ``-7``, ``9.99``."""
    if _string(tokens, i):
        return i + 1
    start = i + 1 if symbol(tokens, i, "-") else i
    if start >= len(tokens) or not _digits(tokens[start]):
        return None
    if symbol(tokens, start + 1, "."):
        fraction = start + 2 < len(tokens) and _digits(tokens[start + 2])
        return start + 3 if fraction else None
    return start + 1


def _digits(token: Token) -> bool:
    return token.kind == "word" and token.text.isdigit()


def literal_row(tokens: Tokens, i: int) -> int | None:
    """``(1, 'x', NULL)``: only literals and the words that stand for one value."""

    def item(tokens: Tokens, i: int) -> int | None:
        return i + 1 if word(tokens, i, *_LITERAL_WORDS) else literal(tokens, i)

    end = separated(tokens, i + 1, item) if symbol(tokens, i, "(") else None
    return end + 1 if end is not None and symbol(tokens, end, ")") else None


def type_name(tokens: Tokens, i: int) -> int | None:
    """``int``, ``varchar(20)``, ``double precision``, ``timestamp with time zone``."""
    end = dotted(tokens, i)
    if end is None:
        return None
    if word(tokens, end, "PRECISION", "VARYING", "UNSIGNED"):
        end += 1
    if symbol(tokens, end, "("):
        size = separated(tokens, end + 1, lambda t, j: j + 1 if _digits_at(t, j) else None)
        if size is None or not symbol(tokens, size, ")"):
            return None
        end = size + 1
    for zone in ("WITH", "WITHOUT"):
        end = words(tokens, end, zone, "TIME", "ZONE") or end
    return end


def _digits_at(tokens: Tokens, i: int) -> bool:
    return i < len(tokens) and _digits(tokens[i])


def value(tokens: Tokens, i: int, *, free: bool) -> int | None:
    """Operands joined by ``+ - * / %`` (and ``||`` where ``free``), each with any ``::type``."""
    end = _operand(tokens, i, free)
    while end is not None:
        if symbol(tokens, end, ":") and symbol(tokens, end + 1, ":"):
            end = type_name(tokens, end + 2)
        elif any(symbol(tokens, end, operator) for operator in "+-*/%"):
            end = _operand(tokens, end + 1, free)
        elif free and symbol(tokens, end, "|") and symbol(tokens, end + 1, "|"):
            end = _operand(tokens, end + 2, free)
        else:
            return end
    return None


def _operand(tokens: Tokens, i: int, free: bool) -> int | None:
    while symbol(tokens, i, "-") or symbol(tokens, i, "+"):
        i += 1
    if symbol(tokens, i, "("):
        return _parenthesized(tokens, i, free)
    if word(tokens, i, *_TYPED_LITERALS) and _string(tokens, i + 1):
        return i + 2
    if free and word(tokens, i, "CASE"):
        return _case(tokens, i + 1)
    if free and word(tokens, i, "EXISTS"):
        return closing(tokens, i + 1)
    if free and word(tokens, i, "VALUES"):  # MySQL: ON DUPLICATE KEY UPDATE a = VALUES(a)
        return _call(tokens, i + 1, free)
    end = dotted(tokens, i)
    if end is None:
        return literal(tokens, i)
    if not symbol(tokens, end, "("):
        return end
    if not free and not (end == i + 1 and word(tokens, i, *VETTED_FUNCTIONS)):
        return None
    return _call(tokens, end, free)


def _parenthesized(tokens: Tokens, i: int, free: bool) -> int | None:
    """``( condition, ... )``; where ``free``, also a whole subquery."""
    if free and word(tokens, i + 1, "SELECT", "WITH"):
        return closing(tokens, i)
    end = separated(tokens, i + 1, lambda t, j: _condition(t, j, free))
    return end + 1 if end is not None and symbol(tokens, end, ")") else None


def _call(tokens: Tokens, i: int, free: bool) -> int | None:
    """The arguments at the ``(`` at ``i``: none, conditions, ``*``, ``year FROM x`` (EXTRACT) or
    ``x AS type`` (CAST)."""
    if symbol(tokens, i + 1, ")"):
        return i + 2
    if free and symbol(tokens, i + 1, "*") and symbol(tokens, i + 2, ")"):
        return i + 3
    if word(tokens, i + 2, "FROM") and name(tokens, i + 1) is not None:
        end = _condition(tokens, i + 3, free)
    else:
        end = separated(tokens, i + 1, lambda t, j: _condition(t, j, free))
        if end is not None and word(tokens, end, "AS"):
            end = type_name(tokens, end + 1)
    return end + 1 if end is not None and symbol(tokens, end, ")") else None


def _case(tokens: Tokens, i: int) -> int | None:
    """``[value] WHEN c THEN v ... [ELSE v] END``, after ``CASE``; only where ``free``."""
    end: int | None = i if word(tokens, i, "WHEN") else value(tokens, i, free=True)
    if end is None or not word(tokens, end, "WHEN"):
        return None
    while word(tokens, end, "WHEN"):
        end = _condition(tokens, end + 1, True)
        if end is None or not word(tokens, end, "THEN"):
            return None
        end = value(tokens, end + 1, free=True)
        if end is None:
            return None
    if word(tokens, end, "ELSE"):
        end = value(tokens, end + 1, free=True)
    return end + 1 if end is not None and word(tokens, end, "END") else None


def _comparison(tokens: Tokens, i: int) -> int | None:
    """Past the longest of ``= < > <= >= <> !=`` at ``i``."""
    for length in (2, 1):
        symbols = tokens[i : i + length]
        text = "".join(t.text for t in symbols if t.kind == "symbol")
        if len(text) == length and text in _COMPARISONS:
            return i + length
    return None


def _test_end(tokens: Tokens, i: int, free: bool) -> int | None:
    """Past the test that may follow a value at ``i`` (``= v``, ``LIKE v``, ``IN (...)``,
    ``BETWEEN a AND b``, ``IS NULL``), ``i`` itself if none does, ``None`` if one is malformed."""
    if word(tokens, i, "IS"):
        after = i + 2 if word(tokens, i + 1, "NOT") else i + 1
        return after + 1 if word(tokens, after, "NULL", "TRUE", "FALSE") else None
    compared = _comparison(tokens, i)
    if compared is not None:
        return value(tokens, compared, free=free)
    start = i + 1 if word(tokens, i, "NOT") else i
    if word(tokens, start, "LIKE", "ILIKE"):
        return value(tokens, start + 1, free=free)
    if word(tokens, start, "IN"):
        opens = symbol(tokens, start + 1, "(")
        return _parenthesized(tokens, start + 1, free) if opens else None
    if word(tokens, start, "BETWEEN"):
        low = value(tokens, start + 1, free=free)
        bounded = low is not None and word(tokens, low, "AND")
        return value(tokens, low + 1, free=free) if low is not None and bounded else None
    return i if start == i else None


def _negations(tokens: Tokens, i: int) -> int:
    while word(tokens, i, "NOT"):
        i += 1
    return i


def _term(tokens: Tokens, i: int, free: bool) -> int | None:
    end = value(tokens, _negations(tokens, i), free=free)
    return None if end is None else _test_end(tokens, end, free)


def _condition(tokens: Tokens, i: int, free: bool) -> int | None:
    """Terms joined by ``AND``, ``OR``, ``XOR`` or ``||``. Only used where the connective cannot
    widen the rows: inside parentheses, or where ``free``."""
    end = _term(tokens, i, free)
    while end is not None:
        if word(tokens, end, "AND", "OR", "XOR"):
            end = _term(tokens, end + 1, free)
        elif symbol(tokens, end, "|") and symbol(tokens, end + 1, "|"):
            end = _term(tokens, end + 2, free)
        else:
            return end
    return None


def free_condition(tokens: Tokens, i: int) -> int | None:
    """A condition that does not decide which existing rows are written."""
    return _condition(tokens, i, True)


def _column(tokens: Tokens, start: int, end: int) -> bool:
    """Whether ``tokens[start:end]`` is exactly a column that can differ from row to row."""
    if dotted(tokens, start) != end or name_text(tokens[end - 1]) in _SAME_IN_EVERY_ROW:
        return False
    if end - start > 1:
        return True
    return tokens[start].kind == "word" and tokens[start].text not in _ROW_CONSTANTS


def _pin_number(tokens: Tokens, i: int) -> int | None:
    """Past a number other than zero, short enough that no database rounds it to zero."""
    end = None if _string(tokens, i) else literal(tokens, i)
    digits = "" if end is None else "".join(t.text for t in tokens[i:end])
    return end if len(digits) <= _MAX_PIN_DIGITS and digits.strip("-.0") else None


def _pin_string(tokens: Tokens, i: int) -> int | None:
    return i + 1 if _string(tokens, i) else None


def _pin_literal(tokens: Tokens, start: int, end: int) -> bool:
    """Whether ``tokens[start:end]`` is exactly a string or a number other than zero."""
    return end in (_pin_string(tokens, start), _pin_number(tokens, start))


def _pin_list(tokens: Tokens, start: int, end: int) -> bool:
    """Whether ``tokens[start:end]`` is exactly ``(<literal>, ...)``, all strings or all numbers:
    comparing a text column with a mixed list, MySQL may turn every word into zero."""
    if not symbol(tokens, start, "("):
        return False
    ends = (separated(tokens, start + 1, item) for item in (_pin_string, _pin_number))
    return symbol(tokens, end - 1, ")") and end - 1 in ends


def _pin(tokens: Tokens, start: int, left: int, end: int) -> bool:
    """Whether the term ``tokens[start:end]``, whose first value ends at ``left``, is a pin."""
    if word(tokens, left, "IN"):
        return _column(tokens, start, left) and _pin_list(tokens, left + 1, end)
    if not symbol(tokens, left, "=") or _comparison(tokens, left) != left + 1:
        return False
    right = left + 1
    return (_column(tokens, start, left) and _pin_literal(tokens, right, end)) or (
        _pin_literal(tokens, start, left) and _column(tokens, right, end)
    )


def _ends_term(tokens: Tokens, i: int) -> bool:
    """Whether nothing at ``i`` can continue the term before it (``(id = 7) = 0`` does)."""
    after = word(tokens, i, "AND", "LIMIT", "ORDER", "RETURNING")
    return i >= len(tokens) or after or symbol(tokens, i, ")")


def _strict_term(tokens: Tokens, i: int) -> tuple[int, bool] | None:
    """One term of a ``WHERE``: its end, and whether it pins rows."""
    inner = _conjunction(tokens, i + 1) if symbol(tokens, i, "(") else None
    if inner is not None and symbol(tokens, inner[0], ")") and _ends_term(tokens, inner[0] + 1):
        return inner[0] + 1, inner[1]
    start = _negations(tokens, i)
    left = value(tokens, start, free=False)
    end = None if left is None else _test_end(tokens, left, False)
    if left is None or end is None or not _ends_term(tokens, end):
        return None
    return end, start == i and _pin(tokens, start, left, end)


def _conjunction(tokens: Tokens, i: int) -> tuple[int, bool] | None:
    """Terms joined by ``AND`` only: the end, and whether at least one pins rows."""
    read = _strict_term(tokens, i)
    while read is not None and word(tokens, read[0], "AND"):
        following = _strict_term(tokens, read[0] + 1)
        read = None if following is None else (following[0], read[1] or following[1])
    return read


def pinned_condition(tokens: Tokens, i: int) -> int | None:
    """Past the condition of a ``WHERE``, only if it is of the known shape and pins its rows."""
    read = _conjunction(tokens, i)
    return read[0] if read is not None and read[1] else None


def pins_rows(predicate: Tokens) -> bool:
    """Whether the whole ``WHERE`` is of the known shape and pins its rows (module docstring)."""
    if not predicate or too_deep(predicate):
        return False
    return pinned_condition(predicate, 0) == len(predicate)
