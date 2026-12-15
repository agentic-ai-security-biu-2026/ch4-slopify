"""The one kind of SQL ``db_query`` runs: a single plain SELECT (docs/CONTRACTS.md 6.1).

``check_select`` accepts a statement only if a small grammar covers all of it, first token to last,
and raises ``UnreadableSqlError`` otherwise. What the grammar does not say is refused, so a clause,
word or operator nobody thought of is never a read:

    statement  [EXPLAIN [ANALYZE]] query [;]
    query      [WITH name AS (query), ...] select [UNION | INTERSECT | EXCEPT [ALL] select ...]
               [ORDER BY ...] [LIMIT n [OFFSET n]] [OFFSET n [ROWS]] [FETCH FIRST n ROWS ONLY]
    select     SELECT [DISTINCT | ALL] item, ... [FROM table, ... joins] [WHERE e]
               [GROUP BY e, ...] [HAVING e]

T-SQL needs no ``;`` between statements, so a bare word after a complete SELECT may start a second
one (``SELECT 1 FROM t SHUTDOWN``). So an alias without AS is at most three characters, which no
T-SQL statement is, and a reserved word (``_RESERVED``) is never a name. Only ``READ_FUNCTIONS`` may
be called, never through a schema (``evil.count()``).

Every choice is made on the next one or two tokens and nothing is read twice, so the work is
linear in the length; nesting is capped at ``MAX_DEPTH``.
"""

from clausewall.sql_statements import READ_FUNCTIONS, Token, UnreadableSqlError

MAX_DEPTH = 40
MAX_SHORT_ALIAS = 3

_RESERVED = frozenset(
    {
        # this grammar's own words
        "ALL", "ANALYZE", "AND", "AS", "ASC", "BETWEEN", "BY", "CASE", "CAST", "CROSS", "DESC",
        "DISTINCT", "ELSE", "END", "EXCEPT", "EXISTS", "EXPLAIN", "EXTRACT", "FALSE", "FETCH",
        "FILTER", "FROM", "FULL", "GROUP", "HAVING", "ILIKE", "IN", "INNER", "INTERSECT",
        "INTERVAL", "IS", "JOIN", "LEFT", "LIKE", "LIMIT", "NATURAL", "NOT", "NULL", "NULLS",
        "OFFSET", "ON", "OR", "ORDER", "OUTER", "OVER", "PARTITION", "RIGHT", "SELECT", "THEN",
        "TRUE", "UNION", "USING", "VALUES", "WHEN", "WHERE", "WINDOW", "WITH",
        # words that write, lock, run or start something in some database
        "ALTER", "ANALYSE", "ATTACH", "BACKUP", "BEGIN", "BREAK", "BULK", "CALL", "CHECKPOINT",
        "CLOSE", "CLUSTER", "COMMIT", "CONNECT", "CONTINUE", "COPY", "CREATE", "CURRVAL", "DBCC",
        "DEALLOCATE", "DECLARE", "DELETE", "DENY", "DETACH", "DISABLE", "DO", "DROP", "DUMP",
        "ENABLE", "EXEC", "EXECUTE", "FOR", "GO", "GOTO", "GRANT", "HANDLER", "IF", "IMPORT",
        "INSERT", "INSTALL", "INTO", "KILL", "LATERAL", "LOAD", "LOCK", "MERGE", "MOVE", "NEXTVAL",
        "OPEN", "OUTFILE", "PRAGMA", "PREPARE", "PRINT", "PROCEDURE", "PURGE", "RAISERROR",
        "READTEXT", "RECEIVE", "RECONFIGURE", "REINDEX", "RENAME", "REPLACE", "RESET", "RESTORE",
        "RETURN", "REVERT", "REVOKE", "ROLLBACK", "SAVE", "SEND", "SET", "SETUSER", "SHUTDOWN",
        "START", "THROW", "TRAN", "TRANSACTION", "TRUNCATE", "UNLOAD", "UNLOCK", "UPDATE",
        "UPDATETEXT", "UPSERT", "USE", "VACUUM", "WAITFOR", "WHILE", "WRITETEXT",
    }
)  # fmt: skip
_OPERATORS = frozenset(
    {"+", "-", "*", "/", "%", "=", "<", ">", "<=", ">=", "<>", "!=", "||", "->", "->>"}
)
_TYPES = frozenset(
    {
        "BIGINT", "BOOLEAN", "CHAR", "DATE", "DATETIME", "DECIMAL", "FLOAT", "INT", "INTEGER",
        "INTERVAL", "JSON", "JSONB", "NUMERIC", "REAL", "SMALLINT", "TEXT", "TIME", "TIMESTAMP",
        "TIMESTAMPTZ", "UUID", "VARCHAR",
    }
)  # fmt: skip
_DATE_LITERALS = frozenset({"DATE", "TIME", "TIMESTAMP"})
_INTERVAL_UNITS = frozenset({"SECOND", "MINUTE", "HOUR", "DAY", "WEEK", "MONTH", "YEAR"})
_FIELDS = _INTERVAL_UNITS | {"EPOCH", "DOW", "DOY", "QUARTER", "ISODOW"}
_JOINS = frozenset({"JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS"})


def check_select(found: tuple[Token, ...]) -> None:
    """Return only if ``found`` is, all of it, one plain SELECT (module docstring)."""
    reader = _Reader(found)
    if reader.take("EXPLAIN"):
        reader.take("ANALYZE")
    reader.query()
    if not reader.at_end():
        raise _refused()


def _refused() -> UnreadableSqlError:
    return UnreadableSqlError("not one plain SELECT the gateway can read in full")


class _Reader:
    def __init__(self, found: tuple[Token, ...]) -> None:
        self._found = found
        # a keyword or symbol to compare with: "" for a string, number or quoted name
        self._keys = [
            t.text.upper() if t.kind == "word" else t.text if t.kind == "symbol" else ""
            for t in found
        ]
        self._at = 0
        self._depth = 0

    # -- the next tokens --

    def key(self, ahead: int = 0) -> str:
        index = self._at + ahead
        return self._keys[index] if index < len(self._keys) else ""

    def kind(self, ahead: int = 0) -> str:
        index = self._at + ahead
        return self._found[index].kind if index < len(self._found) else "end"

    def at_end(self) -> bool:
        return self._at == len(self._found)

    def take(self, *keys: str) -> bool:
        """Step past ``keys`` if they are next, all of them."""
        if any(self.key(i) != key for i, key in enumerate(keys)):
            return False
        self._at += len(keys)
        return True

    def need(self, *keys: str) -> None:
        if not self.take(*keys):
            raise _refused()

    def take_kind(self, kind: str) -> bool:
        if self.kind() != kind:
            return False
        self._at += 1
        return True

    def need_one_of(self, keys: frozenset[str]) -> None:
        if self.key() not in keys:
            raise _refused()
        self._at += 1

    def is_name(self, ahead: int = 0) -> bool:
        kind = self.kind(ahead)
        if kind == "name":  # reading "seq"."NEXTVAL" moves a sequence on
            return self._found[self._at + ahead].text.upper() not in ('"NEXTVAL"', '"CURRVAL"')
        return kind == "word" and self.key(ahead) not in _RESERVED

    def name(self) -> None:
        if not self.is_name():
            raise _refused()
        self._at += 1

    def whole_number(self) -> None:
        if self.kind() != "number" or "." in self._found[self._at].text:
            raise _refused()
        self._at += 1

    # -- queries --

    def query(self) -> None:
        self._depth += 1
        if self._depth > MAX_DEPTH:
            raise _refused()
        if self.take("WITH"):
            self._common_table()
            while self.take(","):
                self._common_table()
        self._select()
        while self.key() in ("UNION", "INTERSECT", "EXCEPT"):
            self._at += 1
            self.take("ALL")
            self._select()
        if self.take("ORDER", "BY"):
            self._order()
        self._limits()
        self._depth -= 1

    def _common_table(self) -> None:
        self.name()
        self.need("AS", "(")
        self.query()
        self.need(")")

    def _select(self) -> None:
        self.need("SELECT")
        if not self.take("DISTINCT"):
            self.take("ALL")
        self._item()
        while self.take(","):
            self._item()
        if self.take("FROM"):
            self._tables()
        if self.take("WHERE"):
            self.expression()
        if self.take("GROUP", "BY"):
            self._expressions()
        if self.take("HAVING"):
            self.expression()

    def _item(self) -> None:
        if self.take("*"):
            return
        self.expression(star=True)
        self._alias()

    def _alias(self) -> None:
        if self.take("AS"):
            self.name()
        elif self.is_name():
            if self.kind() == "word" and len(self._found[self._at].text) > MAX_SHORT_ALIAS:
                raise _refused()
            self._at += 1

    def _tables(self) -> None:
        self._table()
        while True:
            if self.take(","):
                self._table()
            elif self.key() in _JOINS:
                self._join()
            else:
                return

    def _join(self) -> None:
        if self.take("CROSS", "JOIN"):
            self._table()
            return
        if self.key() in ("LEFT", "RIGHT", "FULL"):
            self._at += 1
            self.take("OUTER")
        else:
            self.take("INNER")
        self.need("JOIN")
        self._table()
        if self.take("USING", "("):
            self.name()
            while self.take(","):
                self.name()
            self.need(")")
        else:
            self.need("ON")
            self.expression()

    def _table(self) -> None:
        if self.take("("):
            self.query()
            self.need(")")
        else:
            self._path()
        self._alias()

    def _path(self) -> None:
        self.name()
        while self.take("."):
            self.name()
        if self.key() == "(":
            raise _refused()  # a call, of a function that is not on the list

    def _order(self) -> None:
        while True:
            self.expression()
            if not self.take("ASC"):
                self.take("DESC")
            if self.take("NULLS"):
                self.need_one_of(frozenset({"FIRST", "LAST"}))
            if not self.take(","):
                return

    def _limits(self) -> None:
        if self.take("LIMIT"):
            self.whole_number()
            if self.take(","):
                self.whole_number()
        if self.take("OFFSET"):
            self.whole_number()
            if not self.take("ROWS"):
                self.take("ROW")
        if self.take("FETCH"):
            self.need_one_of(frozenset({"FIRST", "NEXT"}))
            self.whole_number()
            self.need_one_of(frozenset({"ROWS", "ROW"}))
            self.need("ONLY")

    # -- expressions: operands joined by operators; precedence does not matter here --

    def expression(self, *, star: bool = False) -> None:
        self._depth += 1
        if self._depth > MAX_DEPTH:
            raise _refused()
        self._operand(star=star)
        while self._operator():
            pass
        self._depth -= 1

    def _expressions(self) -> None:
        self.expression()
        while self.take(","):
            self.expression()

    def _operator(self) -> bool:
        """Step past one operator and what follows it; False if none is next."""
        if self.key() in _OPERATORS or self.key() in ("AND", "OR"):
            self._at += 1
            self._operand()
        elif self.take("::"):
            self._type()
        elif self.take("IS"):
            self.take("NOT")
            self.need_one_of(frozenset({"NULL", "TRUE", "FALSE"}))
        elif self.key() in ("NOT", "IN", "BETWEEN", "LIKE", "ILIKE"):
            self.take("NOT")
            self._membership()
        else:
            return False
        return True

    def _membership(self) -> None:
        if self.take("IN", "("):
            self._query_or_expressions()
        elif self.take("BETWEEN"):
            self._operand()
            self.need("AND")
            self._operand()
        elif self.take("LIKE") or self.take("ILIKE"):
            self._operand()
        else:
            raise _refused()

    def _query_or_expressions(self) -> None:
        """What stands in parentheses already open, and the closing one."""
        if self.key() in ("SELECT", "WITH"):
            self.query()
        else:
            self._expressions()
        self.need(")")

    def _operand(self, *, star: bool = False) -> None:
        while self.key() in ("NOT", "-", "+"):
            self._at += 1
        if self.take_kind("string") or self.take_kind("number"):
            return
        if self.take("("):
            self._query_or_expressions()
        elif self.key(1) == "(" and self.kind() == "word":
            self._call()
        elif self.key() in _DATE_LITERALS and self.kind(1) == "string":
            self._at += 2
        elif self.take("INTERVAL"):
            self._interval()
        elif self.take("CASE"):
            self._case()
        elif self.key() in ("TRUE", "FALSE", "NULL"):
            self._at += 1
        else:
            self._column(star=star)

    def _column(self, *, star: bool) -> None:
        self.name()
        while self.take("."):
            if star and self.take("*"):
                return
            self.name()
        if self.key() == "(":
            raise _refused()  # evil.count(), "f"()

    def _interval(self) -> None:
        if self.take_kind("number"):
            self.need_one_of(_INTERVAL_UNITS)
        elif self.take_kind("string"):
            if self.key() in _INTERVAL_UNITS:
                self._at += 1
        else:
            raise _refused()

    def _case(self) -> None:
        if self.key() != "WHEN":
            self.expression()
        self.need("WHEN")
        while True:
            self.expression()
            self.need("THEN")
            self.expression()
            if not self.take("WHEN"):
                break
        if self.take("ELSE"):
            self.expression()
        self.need("END")

    def _type(self) -> None:
        if self.take("DOUBLE", "PRECISION"):
            return
        self.need_one_of(_TYPES)
        if self.take("("):
            self.whole_number()
            if self.take(","):
                self.whole_number()
            self.need(")")

    def _call(self) -> None:
        if self.take("EXISTS", "("):
            self.query()
            self.need(")")
        elif self.take("CAST", "("):
            self.expression()
            self.need("AS")
            self._type()
            self.need(")")
        elif self.take("EXTRACT", "("):
            self.need_one_of(_FIELDS)
            self.need("FROM")
            self.expression()
            self.need(")")
        else:
            self.need_one_of(READ_FUNCTIONS)
            self.need("(")
            self._arguments()
            self._window()

    def _arguments(self) -> None:
        if self.take(")") or self.take("*", ")"):
            return
        self.take("DISTINCT")
        self._expressions()
        if self.take("ORDER", "BY"):
            self._order()
        self.need(")")

    def _window(self) -> None:
        if self.take("FILTER", "("):
            self.need("WHERE")
            self.expression()
            self.need(")")
        if self.take("OVER", "("):
            if self.take("PARTITION", "BY"):
                self._expressions()
            if self.take("ORDER", "BY"):
                self._order()
            self.need(")")
