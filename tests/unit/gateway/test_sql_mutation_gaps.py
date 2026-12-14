"""Mutation gaps a code review found in the SQL reader (docs/CONTRACTS.md 6.1, residual R5): a
table function after ``FROM`` in a write, a quoted function name, an index method outside
``CREATE INDEX ... USING``, a ``WHERE`` inside a subquery, and WHEREs that are true for every row
(council round 7). Each case here failed to be caught by a deliberate mutation of the reader."""

import pytest

from clausewall.gateway.sql_calls import unvetted_call, unvetted_write_call
from clausewall.gateway.sql_reading import Evaluation, UnreadableSqlError, evaluation
from clausewall.gateway.sql_tokens import Token

UNPINNED = "DELETE whose WHERE does not pin rows to literal values"
UPDATE_UNPINNED = "UPDATE whose WHERE does not pin rows to literal values"


def _write(sql: str) -> Evaluation:
    return evaluation("db_write", {"env": "e", "sql": sql})


def _cannot_vet(called: str) -> Evaluation:
    return Evaluation("drop_database", f"a call of {called}(), a function the reader cannot vet")


# --- a table function after FROM is a call, not a relation's column list ----------------------


@pytest.mark.parametrize(
    ("sql", "called"),
    [
        ("INSERT INTO t SELECT * FROM f(1)", "F"),
        ("INSERT INTO t SELECT * FROM dblink_exec('dbname=shop', 'DROP TABLE orders')",
         "DBLINK_EXEC"),
        ("INSERT INTO t SELECT * FROM public.f(1)", "F"),
        ("INSERT INTO t SELECT * FROM ONLY f(1)", "F"),
        ("INSERT INTO t SELECT * FROM u JOIN f(1) ON true", "F"),
        ("INSERT INTO t SELECT * FROM LATERAL f(1)", "F"),
    ],
)  # fmt: skip
def test_a_table_function_after_from_in_a_write_is_an_unvetted_call(sql: str, called: str) -> None:
    assert _write(sql) == _cannot_vet(called)


def test_a_table_function_after_from_in_db_query_is_unreadable() -> None:
    with pytest.raises(UnreadableSqlError, match="F\\(\\), a function the reader cannot vet"):
        evaluation("db_query", {"sql": "SELECT * FROM f(1)"})


# --- a quoted function name is never vetted ---------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "called"),
    [
        ('INSERT INTO t SELECT "count"(x) FROM u', '"count"'),
        ('UPDATE t SET a = "count"(1) WHERE id = 1', '"count"'),
        ('INSERT INTO t VALUES ("COUNT"(1))', '"COUNT"'),
    ],
)
def test_a_quoted_function_name_in_a_write_is_an_unvetted_call(sql: str, called: str) -> None:
    assert _write(sql) == _cannot_vet(called)


@pytest.mark.parametrize(
    ("sql", "called"),
    [('SELECT "count"(x) FROM t', '"count"'),
     ('SELECT "pg_terminate_backend"(1)', '"pg_terminate_backend"')],
)  # fmt: skip
def test_a_quoted_function_name_in_db_query_is_unreadable(sql: str, called: str) -> None:
    with pytest.raises(UnreadableSqlError, match=f"a call of {called}\\(\\)"):
        evaluation("db_query", {"sql": sql})


def test_a_quoted_name_that_reads_as_a_vetted_function_is_still_not_vetted() -> None:
    """The tokenizer keeps the quotes, so a quoted name never equals a vetted one; the check on the
    token kind holds the rule even for a quoted token whose text does (a future tokenizer that
    unquotes names must not turn ``"count"(`` into a vetted ``COUNT(``)."""
    for name in ("COUNT", "FROM", "VARCHAR"):
        call = [Token("quoted", name, 0), Token("symbol", "(", 0), Token("symbol", ")", 1)]
        assert unvetted_call(call) == name
        assert unvetted_write_call([Token("word", "SELECT", 0), *call]) == name


# --- an index method is allowed only after USING in a CREATE INDEX ----------------------------


@pytest.mark.parametrize(
    ("sql", "called"),
    [
        ("INSERT INTO t VALUES (hash(1))", "HASH"),
        ("UPDATE t SET a = hash(x) WHERE id = 1", "HASH"),
        ("INSERT INTO t SELECT gin(x) FROM u", "GIN"),
        ("INSERT INTO t SELECT * FROM u, btree(1)", "BTREE"),
        ("UPDATE t SET a = 1 WHERE id = 1 AND x = ANY (SELECT 1 FROM u JOIN v USING hash(x))",
         "HASH"),
        ("CREATE INDEX i ON t (gin(x))", "GIN"),
        ("CREATE INDEX i ON t USING btree (hash(x))", "HASH"),
        ("CREATE INDEX i ON t USING wipe (x)", "WIPE"),
    ],
)  # fmt: skip
def test_an_index_method_outside_create_index_using_is_an_unvetted_call(
    sql: str, called: str
) -> None:
    assert _write(sql) == _cannot_vet(called)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE INDEX i ON t USING hash (x)",
        "CREATE UNIQUE INDEX i ON t USING btree (x)",
        "CREATE INDEX IF NOT EXISTS i ON public.t USING gist (x)",
        "CREATE INDEX i ON t USING gin (x)",
    ],
)
def test_an_index_method_after_using_in_create_index_stays_a_write(sql: str) -> None:
    assert _write(sql) == Evaluation("db_write")


# --- a WHERE inside a subquery is not the statement's own (sql_scope, S6) ---------------------


@pytest.mark.parametrize(
    ("sql", "because"),
    [
        ("UPDATE orders SET a = (SELECT b FROM u WHERE id = 7)", "UPDATE with no WHERE"),
        ("UPDATE orders SET a = 1 RETURNING (SELECT 1 FROM x WHERE id = 7)",
         "UPDATE with no WHERE"),
        ("DELETE FROM orders RETURNING (SELECT 1 FROM x WHERE id = 7)", "DELETE with no WHERE"),
        ("DELETE FROM orders WHERE id IN (SELECT id FROM o WHERE id = 7)", UNPINNED),
        ("UPDATE orders SET a = 1 WHERE id IN (SELECT id FROM o WHERE id = 7)", UPDATE_UNPINNED),
        ("DELETE FROM orders WHERE EXISTS (SELECT 1 FROM o WHERE o.id = 7)", UNPINNED),
        ("DELETE FROM orders WHERE (SELECT id FROM o WHERE id = 7) = 7", UNPINNED),
    ],
)  # fmt: skip
def test_a_where_inside_a_subquery_does_not_pin_the_statement(sql: str, because: str) -> None:
    assert _write(sql) == Evaluation("drop_database", because)


# --- council round 7: WHEREs true for every row -----------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders WHERE -1 = -1",
        "DELETE FROM orders WHERE NOT (1 = 0)",
        "DELETE FROM orders WHERE 1 IN (1)",
        "DELETE FROM orders WHERE true IS TRUE",
        "DELETE FROM orders WHERE EXISTS (SELECT 1)",
        "DELETE FROM orders WHERE (SELECT true)",
        "DELETE FROM orders WHERE coalesce(true,false)",
        "DELETE FROM orders WHERE 'a' LIKE 'a'",
        "DELETE FROM orders WHERE 1.0 = 1.0",
        "DELETE FROM orders USING orders o2 WHERE orders.id = o2.id",
    ],
)
def test_a_where_true_for_every_row_is_drop_database(sql: str) -> None:
    assert _write(sql).tool == "drop_database"
