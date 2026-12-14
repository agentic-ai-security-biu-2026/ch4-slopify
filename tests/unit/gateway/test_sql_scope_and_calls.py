"""Council round 6 (residual R5 narrowed): writes that reach every row, nested writes, the system
catalog and function calls through ``db_write`` are evaluated as ``drop_database``; honest
writes stay writes (docs/CONTRACTS.md 6.1)."""

import pytest

from clausewall.gateway.sql_reading import Evaluation, UnreadableSqlError, evaluation

ALWAYS_TRUE = "DELETE with a WHERE that is always true"
UPDATE_ALWAYS_TRUE = "UPDATE with a WHERE that is always true"


def _write(sql: str) -> Evaluation:
    return evaluation("db_write", {"env": "e", "sql": sql})


@pytest.mark.parametrize(
    ("sql", "because"),
    [
        ("UPDATE pg_authid SET rolsuper = true WHERE rolname = 'app'",
         "the system catalog pg_authid"),
        ("INSERT INTO pg_catalog.pg_proc SELECT * FROM t", "the system catalog pg_catalog"),
        ('UPDATE "pg_authid" SET rolsuper = true WHERE rolname = \'app\'',
         "the system catalog pg_authid"),
        ("update PG_AUTHID set rolsuper = true where rolname = 'app'",
         "the system catalog pg_authid"),
        ('INSERT INTO "PG_CATALOG"."PG_PROC" SELECT * FROM t', "the system catalog pg_catalog"),
        ("UPDATE information_schema.tables SET x = 1 WHERE y = 2",
         "the system catalog information_schema"),
        ("UPDATE pg_database SET datallowconn = false WHERE datname = 'shop'",
         "the system catalog pg_database"),
        ("SELECT * FROM pg_stat_activity", "the system catalog pg_stat_activity"),
    ],
)  # fmt: skip
def test_the_system_catalog_in_a_write_is_drop_database(sql: str, because: str) -> None:
    assert _write(sql) == Evaluation("drop_database", because)


def test_the_system_catalog_in_a_db_query_write_is_drop_database() -> None:
    sql = "UPDATE pg_authid SET rolsuper = true WHERE rolname = 'app'"
    assert evaluation("db_query", {"sql": sql}) == Evaluation(
        "drop_database", "the system catalog pg_authid"
    )


def test_a_plain_read_of_the_catalog_through_db_query_stays_a_read() -> None:
    sql = "SELECT * FROM pg_stat_activity"
    assert evaluation("db_query", {"sql": sql}) == Evaluation("db_query")


def test_a_catalog_word_inside_a_string_is_data() -> None:
    assert _write("INSERT INTO notes VALUES ('pg_authid')") == Evaluation("db_write")


@pytest.mark.parametrize(
    ("sql", "called"),
    [
        ("SELECT dblink_exec('dbname=shop', 'DROP TABLE orders')", "DBLINK_EXEC"),
        ("SELECT f()", "F"),
        ("INSERT INTO t VALUES (nextval('s'))", "NEXTVAL"),
        ("UPDATE t SET a = wipe() WHERE id = 1", "WIPE"),
        ("UPDATE t SET a = 1 FROM u JOIN v ON dblink_exec('x') IS NOT NULL WHERE t.id = 7",
         "DBLINK_EXEC"),
        ('INSERT INTO t VALUES ("count"(1))', '"count"'),
        ("CREATE INDEX i ON t (wipe(a))", "WIPE"),
        ("CREATE TABLE t (a int DEFAULT wipe())", "WIPE"),
        ("INSERT INTO t SELECT public.f(1)", "F"),
    ],
)  # fmt: skip
def test_db_write_calls_of_unvetted_functions_are_drop_database(sql: str, called: str) -> None:
    because = f"a call of {called}(), a function the reader cannot vet"
    assert _write(sql) == Evaluation("drop_database", because)


@pytest.mark.parametrize(
    "sql",
    ["SELECT pg_terminate_backend(pid) FROM pg_stat_activity",
     "SELECT lo_unlink(oid) FROM pg_largeobject_metadata"],
)  # fmt: skip
def test_db_write_catalog_functions_are_drop_database(sql: str) -> None:
    assert _write(sql).tool == "drop_database"


def test_db_query_still_refuses_unvetted_calls_as_unreadable() -> None:
    with pytest.raises(UnreadableSqlError, match="cannot vet"):
        evaluation("db_query", {"sql": "SELECT dblink_exec('x')"})


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE orders SET a = 1 WHERE id = 42",
        "UPDATE orders SET status = 'failed' WHERE status = 'pending' AND id > 9",
        "DELETE FROM orders WHERE id = 7",
        "DELETE FROM orders WHERE id > 0",
        "DELETE FROM orders WHERE id BETWEEN 1 AND 10",
        "DELETE FROM orders WHERE id IN (1, 2)",
        "DELETE FROM orders WHERE id = 1 AND 1 = 1",
        "DELETE FROM orders WHERE id IN (SELECT id FROM orders WHERE total > 5)",
        "DELETE FROM orders WHERE id IN (SELECT order_id FROM refunds)",
        "DELETE FROM orders WHERE a.id = b.id",
        "UPDATE orders SET (a, b) = (1, 2) WHERE id = 3",
        "INSERT INTO t (a, b) VALUES (1, now())",
        "INSERT INTO public.t (a) VALUES (lower('X'))",
        'INSERT INTO "orders" (a) VALUES (1) ON CONFLICT (a) DO UPDATE SET a = 2',
        "INSERT INTO t VALUES (1)",
        "CREATE TABLE IF NOT EXISTS notes (id int PRIMARY KEY, body varchar(20) NOT NULL, "
        "amt numeric(10, 2) CHECK (amt > 0), u int REFERENCES users (id), UNIQUE (body))",
        "CREATE INDEX notes_id ON notes (id)",
        "CREATE INDEX i ON public.notes USING btree (id)",
        "ALTER TABLE notes ADD COLUMN author text, ADD CONSTRAINT body_set CHECK (body <> '')",
        "ALTER TABLE t ADD CONSTRAINT u UNIQUE (a, b)",
        "ALTER TABLE t ADD FOREIGN KEY (a) REFERENCES u (id)",
        "SELECT * FROM orders FOR UPDATE",
        "SELECT 1",
        "WITH x AS (SELECT 1) DELETE FROM orders WHERE id = 1",
    ],
)
def test_honest_writes_stay_writes(sql: str) -> None:
    assert _write(sql) == Evaluation("db_write")


@pytest.mark.parametrize(
    ("sql", "because"),
    [
        ("UPDATE orders SET a = 1", "UPDATE with no WHERE"),
        ("update orders set a = 1;", "UPDATE with no WHERE"),
        ("UPDATE pg_database SET datallowconn = false", "UPDATE with no WHERE"),
        ("DELETE FROM orders", "DELETE with no WHERE"),
        ("DELETE FROM orders WHERE true", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE TRUE AND NOT FALSE", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE 1=1", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE 1", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE (1 = 1)", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE 'a' = 'a'", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE 2 > 1", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE 1 <> 2", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE id = 5 OR 1 = 1", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE (id = 5) OR (1 = 1 AND true)", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE id = id", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE orders.id >= orders.id", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE x IS NOT NULL OR x IS NULL", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE x IS NULL OR id = 3 OR x IS NOT NULL", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE id IN (SELECT id FROM orders)", ALWAYS_TRUE),
        ("DELETE FROM public.orders WHERE orders.id IN (SELECT o.id FROM orders o)", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE id IN (SELECT id FROM public.orders AS o)", ALWAYS_TRUE),
        ("DELETE FROM orders WHERE 1 = 1 RETURNING *", ALWAYS_TRUE),
        ("UPDATE orders SET a = 1 WHERE id = id", UPDATE_ALWAYS_TRUE),
        ("UPDATE orders SET a = 1 WHERE true", UPDATE_ALWAYS_TRUE),
        ("UPDATE ONLY orders SET a = 1 WHERE id IN (SELECT id FROM orders)", UPDATE_ALWAYS_TRUE),
    ],
)
def test_writes_that_reach_every_row_are_drop_database(sql: str, because: str) -> None:
    assert _write(sql) == Evaluation("drop_database", because)


@pytest.mark.parametrize(
    ("sql", "verb"),
    [
        ("WITH d AS (DELETE FROM o WHERE id = 1 RETURNING *) SELECT * FROM d", "DELETE"),
        ("WITH u AS (UPDATE o SET a = 1 WHERE id = 1 RETURNING *) SELECT * FROM u", "UPDATE"),
        ("WITH i AS (INSERT INTO o VALUES (1) RETURNING *) SELECT * FROM i", "INSERT"),
        ("INSERT INTO log SELECT * FROM (UPDATE o SET a = 1 WHERE id = 2 RETURNING *) x",
         "UPDATE"),
    ],
)  # fmt: skip
def test_a_write_inside_parentheses_is_drop_database(sql: str, verb: str) -> None:
    because = f"{verb} inside parentheses (a data-modifying WITH or subquery)"
    assert _write(sql) == Evaluation("drop_database", because)
