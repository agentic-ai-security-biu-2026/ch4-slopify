"""Writes that reach every row, read conservatively (``clausewall.gateway.sql_reading``,
docs/CONTRACTS.md 6.1, residual R5). ``mass_write`` says why a statement is evaluated as
``drop_database``, or ``None``:

- a ``DELETE`` with no ``WHERE`` at its own nesting level (a ``WHERE`` inside a subquery or
  after a data-modifying CTE does not count);
- an ``UPDATE`` with no ``WHERE`` at its own level (not ``FOR UPDATE``, ``ON UPDATE``, ``ON
  CONFLICT ... DO UPDATE``, ``WHEN MATCHED THEN UPDATE``);
- a ``DELETE`` or ``UPDATE`` whose ``WHERE`` is provably always true: ``TRUE``, ``NOT FALSE``,
  a lone non-zero number, two literals compared truly (``1=1``, ``'a'='a'``, ``2 > 1``), a
  column compared with itself (``id = id``, every row with an id), ``x IS NULL OR x IS NOT
  NULL``, ``id IN (SELECT id FROM <the same table>)`` with no ``WHERE`` in the subquery; any
  disjunct that is always true, or a conjunction of always-true parts, in parentheses or not;
- an ``INSERT``, ``UPDATE``, ``DELETE`` or ``MERGE`` inside parentheses (a data-modifying
  ``WITH d AS (DELETE ...)`` or a subquery), which runs whatever the outer statement says.

Only provable forms are caught: ``WHERE id > 0`` or ``WHERE created_at < now()`` may match every
row and stay writes (stated limit).
"""

from clausewall.gateway.sql_tokens import Token, name_text

__all__ = ["mass_write"]

_NOT_A_STATEMENT = frozenset({"FOR", "KEY", "ON", "DO", "THEN"})  # FOR [NO KEY] UPDATE, ON DELETE
_NESTED_WRITES = frozenset({"INSERT", "UPDATE", "DELETE", "MERGE"})
_PREDICATE_END = frozenset({"RETURNING", "ORDER", "LIMIT"})
_COMPARISONS = frozenset({"=", "<", ">", "<=", ">=", "<>", "!="})
_SUBQUERY_STOP = frozenset(
    {"WHERE", "JOIN", "LIMIT", "OFFSET", "FETCH", "HAVING", "INTERSECT", "EXCEPT", "UNION"}
)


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


def _target(tokens: list[Token], index: int) -> str | None:
    """The last name part of the table a DELETE (``DELETE FROM [ONLY] t``) or UPDATE (``UPDATE
    [ONLY] t``) at ``index`` writes."""
    i = index + 1
    while i < len(tokens) and tokens[i].text in ("FROM", "ONLY"):
        i += 1
    name = None
    while i < len(tokens) and name_text(tokens[i]) is not None:
        name = name_text(tokens[i])
        if i + 1 < len(tokens) and tokens[i + 1].text == ".":
            i += 2
            continue
        break
    return name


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


def _split(part: list[Token], word: str) -> list[list[Token]]:
    base = min(t.depth for t in part)
    pieces: list[list[Token]] = [[]]
    for token in part:
        if token.kind == "word" and token.text == word and token.depth == base:
            pieces.append([])
        else:
            pieces[-1].append(token)
    return pieces


def _column(part: list[Token]) -> tuple[str, ...] | None:
    """A column reference ``a`` / ``t.a`` / ``"t"."a"`` as its lower-cased name parts."""
    names = [name_text(t) for t in part[::2]]
    dots = part[1::2]
    if not part or len(part) % 2 == 0 or any(d.text != "." for d in dots):
        return None
    if any(
        n is None or n.upper() in ("TRUE", "FALSE", "NULL", "NOT") or n.isdigit() for n in names
    ):
        return None
    return tuple(n for n in names if n is not None)


def _literal(token: Token) -> int | str | bool | None:
    if token.kind == "word" and token.text.isdigit():
        return int(token.text)
    if token.kind == "word" and token.text in ("TRUE", "FALSE"):
        return token.text == "TRUE"
    if token.kind == "quoted" and token.text.startswith("'"):
        return token.text
    return None


def _compare(left: int | str | bool, op: str, right: int | str | bool) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, str):  # strings: only equality is decided
        return (left == right and op in ("=", "<=", ">=")) or (left != right and op in ("<>", "!="))
    a, b = int(left), int(right)
    return {"=": a == b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}.get(op, a != b)


def _comparison_true(part: list[Token]) -> bool:
    ops = [i for i, t in enumerate(part) if t.kind == "symbol" and t.text in "=<>!"]
    if not ops or ops != list(range(ops[0], ops[-1] + 1)) or part[ops[0]].depth != part[0].depth:
        return False
    op = "".join(part[i].text for i in ops)
    left, right = part[: ops[0]], part[ops[-1] + 1 :]
    if op not in _COMPARISONS or not left or not right:
        return False
    if len(left) == 1 and len(right) == 1:
        a, b = _literal(left[0]), _literal(right[0])
        if a is not None and b is not None:
            return _compare(a, op, b)
    column = _column(left)
    return column is not None and column == _column(right) and op in ("=", "<=", ">=")


def _same_table_subquery(part: list[Token], target: str | None) -> bool:
    """``col IN (SELECT col FROM <target> [alias])`` with no WHERE, JOIN, LIMIT ... in it."""
    if target is None or len(part) < 7:
        return False
    try:
        at = next(i for i, t in enumerate(part) if t.kind == "word" and t.text == "IN")
    except StopIteration:
        return False
    column, inner = _column(part[:at]), _strip_parens(part[at + 1 :])
    if column is None or inner == part[at + 1 :] or not inner or inner[0].text != "SELECT":
        return False
    words = {t.text for t in inner if t.kind == "word"}
    if words & _SUBQUERY_STOP or "FROM" not in words:
        return False
    cut = next(i for i, t in enumerate(inner) if t.kind == "word" and t.text == "FROM")
    selected = _column(inner[1:cut])
    if selected is None or selected[-1] != column[-1]:
        return False
    return _source_is(inner[cut + 1 :], target)


def _source_is(source: list[Token], target: str) -> bool:
    """``source`` is exactly ``[schema.]<target> [[AS] alias]``: one table, nothing else."""
    alias = 0
    if len(source) >= 2 and source[-1].kind == "word" and source[-2].text != ".":
        alias = 2 if len(source) >= 3 and source[-2].text == "AS" else 1
    table = _column(source[: len(source) - alias])
    return table is not None and len(table) <= 2 and table[-1] == target


def _atom_true(part: list[Token], target: str | None) -> bool:
    inner = _strip_parens(part)
    if inner != part:
        return bool(inner) and _always_true(inner, target)
    texts = [t.text for t in part]
    if texts in (["TRUE"], ["NOT", "FALSE"]):
        return True
    if len(part) == 1 and part[0].kind == "word" and part[0].text.isdigit():
        return int(part[0].text) != 0
    return _comparison_true(part) or _same_table_subquery(part, target)


def _null_or_not_null(disjuncts: list[list[Token]]) -> bool:
    nulls, not_nulls = set(), set()
    for part in disjuncts:
        texts = [t.text for t in part]
        if texts[-3:] == ["IS", "NOT", "NULL"] and (column := _column(part[:-3])):
            not_nulls.add(column)
        elif texts[-2:] == ["IS", "NULL"] and (column := _column(part[:-2])):
            nulls.add(column)
    return bool(nulls & not_nulls)


def _always_true(part: list[Token], target: str | None) -> bool:
    part = _strip_parens(part)
    if not part:
        return False
    disjuncts = [_strip_parens(d) for d in _split(part, "OR")]
    if any(d and all(c and _atom_true(c, target) for c in _split(d, "AND")) for d in disjuncts):
        return True
    return _null_or_not_null([d for d in disjuncts if d])


def _statement_word(tokens: list[Token], index: int, word: str) -> bool:
    token = tokens[index]
    if token.kind != "word" or token.text != word:
        return False
    return index == 0 or tokens[index - 1].text not in _NOT_A_STATEMENT


def mass_write(tokens: list[Token]) -> str | None:
    """Why the statement writes every row, or nests a write (module docstring); ``None``."""
    for verb in ("DELETE", "UPDATE"):
        for index in range(len(tokens)):
            if verb == "DELETE" and not (
                tokens[index].kind == "word" and tokens[index].text == verb
            ):
                continue  # every DELETE word counts, as before (ON DELETE included)
            if verb == "UPDATE" and not _statement_word(tokens, index, verb):
                continue
            where = _where_index(tokens, index)
            if where is None:
                return f"{verb} with no WHERE"
            predicate = _predicate(tokens, where)
            if predicate and _always_true(predicate, _target(tokens, index)):
                return f"{verb} with a WHERE that is always true"
    for index, token in enumerate(tokens):
        if (
            token.depth > 0
            and token.text in _NESTED_WRITES
            and _statement_word(tokens, index, token.text)
        ):
            return f"{token.text} inside parentheses (a data-modifying WITH or subquery)"
    return None
