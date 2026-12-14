"""The SQL classifier (docs/CONTRACTS.md 6.1, residual R5): what a statement does, and what the
gateway refuses to guess about."""

import pytest

from clausewall.gateway.sql_reading import UnreadableSqlError, evaluated_tool, sql_effect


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
