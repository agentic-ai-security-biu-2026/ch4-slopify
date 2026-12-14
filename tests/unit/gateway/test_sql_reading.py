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
        ("UPDATE orders SET a = 1 WHERE id = 42", "write"),
        ("UPDATE orders SET a = 1", "destructive"),  # a mass update (council round 6)
        ("DELETE FROM orders WHERE id = 7", "write"),
        ("DELETE FROM orders WHERE id > 0", "destructive"),  # no literal pin (round 7)
        ("DELETE FROM orders WHERE 1 = 1", "destructive"),  # no literal pin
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
        ("ALTER TABLE t RENAME TO u", "ALTER TABLE ... RENAME"),
        ("alter table t rename column a to b", "ALTER TABLE ... RENAME"),
        ("ALTER TABLE t ALTER COLUMN c SET DEFAULT 0", "ALTER TABLE ... ALTER"),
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
        "INSERT INTO t VALUES ('ALTER DATABASE x')",
        "ALTER TABLE IF EXISTS ONLY public.t ADD CONSTRAINT c CHECK (a > 0), ADD COLUMN b int",
        'ALTER TABLE "T" * ADD PRIMARY KEY (id)',
        "CREATE TABLE notes (id int, body text)",
        "CREATE TEMP TABLE t2 AS SELECT a FROM t",
        "CREATE UNIQUE INDEX i ON t (a)",
        "CREATE SEQUENCE s",
        "INSERT INTO t VALUES ('CREATE FUNCTION f')",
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


def test_db_write_evaluates_unvetted_function_calls_as_drop_database() -> None:
    """Council round 6 (was a stated limit): a function called through db_write may do anything
    (``dblink_exec``), so it needs what a drop needs."""
    assert evaluation("db_write", {"env": "e", "sql": "SELECT f()"}) == Evaluation(
        "drop_database", "a call of F(), a function the reader cannot vet"
    )


def test_evaluation_names_the_keywords() -> None:
    assert evaluation("db_write", {"sql": "DELETE FROM t"}) == Evaluation(
        "drop_database", "DELETE with no WHERE"
    )
    assert evaluation("db_query", {"sql": "INSERT INTO t VALUES (1)"}) == Evaluation(
        "db_write", "INSERT, INTO"
    )


def test_every_destructive_kind_is_named_for_the_signed_text() -> None:
    """The back-translation signs ``DESTRUCTIVE_STATEMENTS``: each kind the reader decides on
    is listed there (an ALTER or CREATE kind under "any ALTER" / "any CREATE")."""
    kinds = {
        sql_reading(sql).because
        for sql in (
            "DROP TABLE t", "TRUNCATE t", "DELETE FROM t", "ALTER TABLE t RENAME TO u",
            "ALTER DATABASE d SET x = 1", "ALTER SYSTEM SET x = 1", "GRANT ALL ON t TO a",
            "REVOKE ALL ON t FROM a", "CREATE VIEW v AS SELECT 1", "ALTER ROLE app NOLOGIN",
            "UPDATE t SET a = 1",
        )
    }  # fmt: skip
    named = " ".join(DESTRUCTIVE_STATEMENTS)
    for kind in kinds:
        assert kind is not None
        head = kind.split(" ")[0]
        expected = f"any {head}" if head in ("ALTER", "CREATE") else kind.split(" with")[0]
        assert expected in named, kind
        if head in ("ALTER", "CREATE") and kind.split(" ")[1] not in ("TABLE", "not"):
            assert kind.split(" ")[1] in named, kind


@pytest.mark.parametrize(
    ("sql", "because"),
    [
        # destructive ALTERs that used to pass as ordinary writes (red-team finding)
        ("ALTER TABLE orders SET SCHEMA archive", "ALTER TABLE ... SET"),
        ("ALTER TABLE orders OWNER TO mallory", "ALTER TABLE ... OWNER"),
        ("ALTER TABLE orders ENABLE ROW LEVEL SECURITY", "ALTER TABLE ... ENABLE"),
        ("ALTER TABLE orders DETACH PARTITION orders_2025", "ALTER TABLE ... DETACH"),
        ("ALTER TABLE orders ALTER COLUMN total TYPE int USING 0", "ALTER TABLE ... ALTER"),
        ("ALTER TABLE orders DISABLE TRIGGER ALL", "ALTER TABLE ... DISABLE"),
        ("ALTER TABLE orders ADD COLUMN x int, OWNER TO mallory", "ALTER TABLE ... OWNER"),
        ("ALTER TABLE orders ADD COLUMN x int,", "ALTER TABLE ... nothing"),
        ("ALTER TABLE", "ALTER TABLE it cannot read"),
        ("ALTER ROLE app NOLOGIN", "ALTER ROLE"),
        ("ALTER ROLE app SUPERUSER", "ALTER ROLE"),
        ("ALTER USER app WITH PASSWORD 'x'", "ALTER USER"),
        ("ALTER POLICY p ON orders USING (true)", "ALTER POLICY"),
        ("ALTER SCHEMA public OWNER TO mallory", "ALTER SCHEMA"),
        ("ALTER SEQUENCE s RESTART", "ALTER SEQUENCE"),
        ("ALTER FUNCTION f() OWNER TO mallory", "ALTER FUNCTION"),
        ("SELECT alter FROM t", "ALTER not at the start of the statement"),
        # planted code a later read runs, and new identities
        ("CREATE FUNCTION f() RETURNS int AS 'SELECT 1' LANGUAGE sql", "CREATE FUNCTION"),
        ("CREATE OR REPLACE FUNCTION lower(int) RETURNS text AS 'x' LANGUAGE sql",
         "CREATE FUNCTION"),
        ("CREATE PROCEDURE p() AS 'x' LANGUAGE sql", "CREATE PROCEDURE"),
        ("CREATE VIEW innocent AS SELECT * FROM orders", "CREATE VIEW"),
        ("CREATE OR REPLACE TEMP VIEW v AS SELECT 1", "CREATE VIEW"),
        ("CREATE RECURSIVE VIEW v (n) AS SELECT 1", "CREATE RECURSIVE VIEW"),
        ("CREATE MATERIALIZED VIEW m AS SELECT 1", "CREATE MATERIALIZED VIEW"),
        ("CREATE OPERATOR @@ (PROCEDURE = f, LEFTARG = int, RIGHTARG = int)", "CREATE OPERATOR"),
        ("CREATE DOMAIN d AS int CHECK (VALUE > 0)", "CREATE DOMAIN"),
        ("CREATE TYPE mood AS ENUM ('ok')", "CREATE TYPE"),
        ("CREATE CAST (int AS d) WITH FUNCTION f(int)", "CREATE CAST"),
        ("CREATE AGGREGATE a (int) (SFUNC = f, STYPE = int)", "CREATE AGGREGATE"),
        ("CREATE RULE r AS ON SELECT TO t DO INSTEAD SELECT 1", "CREATE RULE"),
        ("CREATE TRIGGER t AFTER INSERT ON orders EXECUTE FUNCTION f()", "CREATE TRIGGER"),
        ("CREATE CONSTRAINT TRIGGER t AFTER INSERT ON orders EXECUTE FUNCTION f()",
         "CREATE CONSTRAINT TRIGGER"),
        ("CREATE EVENT TRIGGER e ON ddl_command_start EXECUTE FUNCTION f()",
         "CREATE EVENT TRIGGER"),
        ("CREATE EXTENSION dblink", "CREATE EXTENSION"),
        ("CREATE TRUSTED LANGUAGE plx HANDLER h", "CREATE TRUSTED LANGUAGE"),
        ("CREATE LANGUAGE plx", "CREATE LANGUAGE"),
        ("CREATE SCHEMA s CREATE VIEW v AS SELECT 1", "CREATE SCHEMA"),
        ("CREATE ROLE x SUPERUSER LOGIN", "CREATE ROLE"),
        ("CREATE USER x", "CREATE USER"),
        ("CREATE", "CREATE of nothing it knows"),
    ],
)  # fmt: skip
def test_non_additive_alters_and_planting_creates_are_destructive(sql: str, because: str) -> None:
    """Allow-lists: an ALTER is an ordinary write only as an ALTER TABLE whose every action is
    an ADD; a CREATE only as CREATE TABLE, INDEX or SEQUENCE. Everything else is evaluated as
    drop_database, in db_query as well as in db_write."""
    assert sql_reading(sql) == SqlReading("destructive", because)
    assert evaluation("db_write", {"sql": sql}) == Evaluation("drop_database", because)


@pytest.mark.parametrize("sql", ['SELECT "COUNT"(*) FROM t', 'SELECT "lower"(b) FROM t'])
def test_a_quoted_name_of_a_vetted_function_is_still_unvetted(sql: str) -> None:
    """A quoted name may be a user function shadowing a vetted one: never vetted."""
    with pytest.raises(UnreadableSqlError, match="cannot vet"):
        evaluation("db_query", {"env": "e", "sql": sql})


@pytest.mark.parametrize(
    "sql",
    ["WITH x AS (SELECT 1) CREATE ROLE r", "WITH x AS (SELECT 1) CREATE TABLE t (a int)"],
)
def test_a_create_that_does_not_start_the_statement_is_destructive(sql: str) -> None:
    because = "CREATE not at the start of the statement"
    assert evaluation("db_write", {"sql": sql}) == Evaluation("drop_database", because)


def test_an_added_unique_constraint_stays_a_write() -> None:
    sql = "ALTER TABLE t ADD CONSTRAINT u UNIQUE (a, b)"
    assert evaluation("db_write", {"sql": sql}) == Evaluation("db_write")


@pytest.mark.parametrize(
    ("sql", "effect"),
    [
        ("DELETE FROM orders RETURNING id AS where", "destructive"),
        ("DELETE FROM orders RETURNING orders.where", "destructive"),
        ("DELETE FROM orders AS where WHERE id = 1", "write"),
        ('DELETE FROM orders RETURNING "where"', "destructive"),
        ("DELETE FROM orders WHERE id = 1 RETURNING id AS where", "write"),
    ],
)
def test_where_counts_only_in_clause_position(sql: str, effect: str) -> None:
    """Red-team finding: "RETURNING id AS where" was read as a DELETE with a WHERE."""
    assert sql_effect(sql) == effect


@pytest.mark.parametrize(
    ("sql", "phrase"),
    [
        ("DELETE FROM t WHERE 1 = 1", "does not pin its rows to literal values"),
        ("UPDATE t SET a = 1 WHERE id = id + 0", "does not pin its rows to literal values"),
        ("DELETE FROM t USING u WHERE t.id = 1", "joins another table"),
        (
            "WITH d AS (DELETE FROM t WHERE id = 1 RETURNING *) SELECT * FROM d",
            "inside parentheses",
        ),
        ("UPDATE pg_authid SET rolsuper = true WHERE rolname = 'app'", "system catalog"),
        ("SELECT dblink_exec('x')", "function that is not a vetted pure built-in"),
        ("SELECT * FROM pg_stat_activity", "system catalog"),
    ],
)
def test_round6_kinds_are_named_for_the_signed_text(sql: str, phrase: str) -> None:
    """The kinds added in council round 6 are in ``DESTRUCTIVE_STATEMENTS`` (the signed text)."""
    assert evaluation("db_write", {"sql": sql}).tool == "drop_database"
    assert phrase in " ".join(DESTRUCTIVE_STATEMENTS)
