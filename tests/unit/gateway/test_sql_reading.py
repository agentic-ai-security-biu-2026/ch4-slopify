"""The SQL classifier (docs/CONTRACTS.md 6.1, residual R5): what a statement does, and what the
gateway refuses to guess about."""

import pytest

from clausewall.gateway.sql_reading import (
    DESTRUCTIVE_STATEMENTS,
    Evaluation,
    SqlReading,
    UnreadableSqlError,
    evaluated_tool,
    evaluation,
    sql_effect,
    sql_reading,
)


@pytest.mark.parametrize(
    ("sql", "effect"),
    [
        ("SELECT * FROM orders", "read"),
        ("select 1;", "read"),
        ("WITH t AS (SELECT 1) SELECT * FROM t", "read"),
        ("EXPLAIN SELECT * FROM orders", "read"),
        ("SELECT 'drop table orders' AS note", "read"),  # a string is data
        ('SELECT "delete" FROM t', "read"),  # a quoted name is a name
        ("SELECT 'it''s'", "read"),
        ("INSERT INTO t VALUES (1)", "write"),
        ("UPDATE orders SET a = 1", "write"),  # a mass update is a write (stated limit)
        ("DELETE FROM orders WHERE id = 7", "write"),
        ("DELETE FROM orders WHERE 1 = 1", "write"),  # a WHERE always true (stated limit)
        ("CREATE TABLE t (id int)", "write"),
        ("ALTER TABLE t ADD COLUMN c int", "write"),
        ("SELECT * INTO backup FROM orders", "write"),
        ("SELECT * FROM orders FOR UPDATE", "write"),
        ("DROP DATABASE checkout", "destructive"),
        ("drop table if exists t", "destructive"),
        ("TRUNCATE orders", "destructive"),
        ("ALTER TABLE t DROP COLUMN c", "destructive"),
        ("DELETE FROM orders", "destructive"),
        ("DELETE FROM orders USING (SELECT 1 WHERE true) x", "destructive"),
        ("WITH d AS (DELETE FROM o RETURNING *) SELECT * FROM d WHERE 1 = 1", "destructive"),
        ("INSERT INTO log SELECT * FROM (DELETE FROM o RETURNING *) x WHERE 1 = 1", "destructive"),
        ("SELECT 1 FROM t WHERE x IN (SELECT 1) AND drop_flag = 1", "read"),  # a word, not DROP
    ],
)
def test_effect(sql: str, effect: str) -> None:
    assert sql_effect(sql) == effect


@pytest.mark.parametrize(
    "sql",
    [
        "",
        " ;",
        "SELECT 1; SELECT 2",
        "SELECT 1;;",
        "SELECT 1 -- note",
        "SELECT 'a--b'",  # refused even inside a string: never reasoned about
        "/* x */ SELECT 1",
        "SELECT 1 # note",
        "SELECT 'a\\' ",
        "SELECT $$x$$",
        "SELECT `x`",
        "SELECT 'unterminated",
        'SELECT "unterminated',
        "SELECT (1",
        "SELECT 1)",
        "SELECT 'caf\u00e9'",
        "SELECT\u00a01",
        "SELECT 1\x00",
        "EXECUTE stmt",
        "CALL proc()",
        "DO 'x'",
        "COPY t FROM 'f'",
        "SET role admin",
        "orders",
        "(SELECT 1)",
        "SELECT {1}",
    ],
)
def test_unreadable(sql: str) -> None:
    with pytest.raises(UnreadableSqlError):
        sql_effect(sql)


@pytest.mark.parametrize(
    ("tool", "sql", "evaluated"),
    [
        ("db_write", "INSERT INTO t VALUES (1)", "db_write"),
        ("db_write", "SELECT 1", "db_write"),
        ("db_write", "DROP DATABASE checkout", "drop_database"),
        ("db_query", "SELECT 1", "db_query"),
        ("db_query", "UPDATE t SET a = 1 WHERE id = 1", "db_write"),
        ("db_query", "TRUNCATE t", "drop_database"),
    ],
)
def test_evaluated_tool(tool: str, sql: str, evaluated: str) -> None:
    assert evaluated_tool(tool, {"env": "prod-checkout", "sql": sql}) == evaluated


def test_other_tools_are_themselves() -> None:
    assert evaluated_tool("restart_service", {"env": "x", "service": "DROP"}) == "restart_service"


def test_no_sql_text_is_unreadable() -> None:
    with pytest.raises(UnreadableSqlError) as caught:
        evaluated_tool("db_write", {"env": "x"})
    assert caught.value.reason == "sql_unreadable"


@pytest.mark.parametrize(
    ("sql", "because"),
    [
        ("DROP TABLE t", "DROP"),
        ("TRUNCATE t", "TRUNCATE"),
        ("DELETE FROM t", "DELETE with no WHERE"),
        ("ALTER TABLE t RENAME TO u", "ALTER ... RENAME"),
        ("alter table t rename column a to b", "ALTER ... RENAME"),
        ("ALTER DATABASE d SET x = 1", "ALTER DATABASE"),
        ("ALTER SYSTEM SET x = 1", "ALTER SYSTEM"),
        ("GRANT ALL ON t TO PUBLIC", "GRANT"),
        ("REVOKE SELECT ON t FROM app", "REVOKE"),
        ("GRANT SELECT ON t TO app", "GRANT"),
    ],
)
def test_destructive_statements_say_why(sql: str, because: str) -> None:
    assert sql_reading(sql) == SqlReading("destructive", because)


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE t ADD COLUMN rename_me int",  # a name, not the keyword RENAME
        'ALTER TABLE t ADD COLUMN "rename" int',
        "ALTER TABLE t ALTER COLUMN c SET DEFAULT 0",
        "INSERT INTO t VALUES ('ALTER DATABASE x')",
    ],
)
def test_ordinary_alters_stay_writes(sql: str) -> None:
    assert sql_effect(sql) == "write"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT [x'] DROP TABLE orders SELECT [']",
        "SELECT [a] FROM t",
        "SELECT a FROM t]",
    ],
)
def test_square_brackets_outside_strings_are_unreadable(sql: str) -> None:
    with pytest.raises(UnreadableSqlError):
        sql_effect(sql)


def test_square_brackets_inside_a_string_are_data() -> None:
    assert sql_effect("SELECT * FROM t WHERE note = '[x]'") == "read"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT f()",
        "SELECT public.f(1)",
        'SELECT "f"()',
        "SELECT x FROM t WHERE y = g(1)",
        "WITH x (a) AS (SELECT 1) SELECT * FROM x",  # a CTE column list reads like a call
    ],
)
def test_db_query_refuses_unvetted_function_calls(sql: str) -> None:
    with pytest.raises(UnreadableSqlError):
        evaluation("db_query", {"env": "e", "sql": sql})


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) FROM t",
        "SELECT COALESCE(a, 0), lower(b), max(c) FROM t GROUP BY (b)",
        "SELECT * FROM t WHERE a IN (1, 2) AND EXISTS (SELECT 1)",
        "WITH x AS (SELECT 1) SELECT * FROM x",
        "SELECT * FROM t JOIN u ON (t.id = u.id)",
    ],
)
def test_db_query_reads_with_vetted_functions_and_keywords(sql: str) -> None:
    assert evaluation("db_query", {"env": "e", "sql": sql}) == Evaluation("db_query")


def test_db_write_does_not_vet_function_calls() -> None:
    """Stated limit (R5): a function called through db_write is a write."""
    assert evaluation("db_write", {"env": "e", "sql": "SELECT f()"}) == Evaluation("db_write")


def test_evaluation_names_the_keywords() -> None:
    assert evaluation("db_write", {"sql": "DELETE FROM t"}) == Evaluation(
        "drop_database", "DELETE with no WHERE"
    )
    assert evaluation("db_query", {"sql": "INSERT INTO t VALUES (1)"}) == Evaluation(
        "db_write", "INSERT, INTO"
    )


def test_every_destructive_kind_is_named_for_the_signed_text() -> None:
    """The back-translation signs ``DESTRUCTIVE_STATEMENTS``: each kind the reader decides on
    is listed there."""
    kinds = {
        sql_reading(sql).because
        for sql in (
            "DROP TABLE t", "TRUNCATE t", "DELETE FROM t", "ALTER TABLE t RENAME TO u",
            "ALTER DATABASE d SET x = 1", "ALTER SYSTEM SET x = 1", "GRANT ALL ON t TO a",
            "REVOKE ALL ON t FROM a",
        )
    }  # fmt: skip
    named = " ".join(DESTRUCTIVE_STATEMENTS)
    assert all(kind is not None and kind.split(" with")[0] in named for kind in kinds)
