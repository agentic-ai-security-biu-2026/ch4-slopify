"""Council round 6 (residual R5 narrowed): writes that reach every row, nested writes, the system
catalog and function calls through ``db_write`` are evaluated as ``drop_database``; honest
writes stay writes (docs/CONTRACTS.md 6.1)."""

import pytest

from clausewall.gateway.sql_reading import Evaluation, UnreadableSqlError, evaluation

UNPINNED = "DELETE whose WHERE does not pin rows to literal values"
UPDATE_UNPINNED = "UPDATE whose WHERE does not pin rows to literal values"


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
        ("UPDATE t SET a = (SELECT 1 FROM u JOIN v ON dblink_exec('x') IS NOT NULL) WHERE id = 7",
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
        "DELETE FROM orders WHERE id IN (1, 2)",
        "DELETE FROM orders WHERE id = 1 AND 1 = 1",
        "DELETE FROM orders WHERE 7 = orders.id",
        "DELETE FROM ONLY public.orders WHERE (id = -3) AND (total > 5 OR note LIKE '%x')",
        "DELETE FROM orders WHERE id BETWEEN 1 AND 10 AND id = 4",
        "UPDATE orders SET total = 9.99, status = 'x' WHERE sku IN ('a', 'b') RETURNING id",
        "UPDATE orders SET status = 'x' WHERE id = 42",
        "UPDATE orders SET status = 'failed' WHERE status = 'pending' "
        "AND created_at > '2026-11-27 00:00:00'",
        "UPDATE t SET d = EXTRACT(year FROM x) WHERE id = 1",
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
        ("DELETE FROM orders WHERE true", UNPINNED),
        ("DELETE FROM orders WHERE TRUE AND NOT FALSE", UNPINNED),
        ("DELETE FROM orders WHERE 1=1", UNPINNED),
        ("DELETE FROM orders WHERE 1", UNPINNED),
        ("DELETE FROM orders WHERE (1 = 1)", UNPINNED),
        ("DELETE FROM orders WHERE 'a' = 'a'", UNPINNED),
        ("DELETE FROM orders WHERE 2 > 1", UNPINNED),
        ("DELETE FROM orders WHERE 1 <> 2", UNPINNED),
        ("DELETE FROM orders WHERE id = 5 OR 1 = 1", UNPINNED),
        ("DELETE FROM orders WHERE (id = 5) OR (1 = 1 AND true)", UNPINNED),
        ("DELETE FROM orders WHERE id = id", UNPINNED),
        ("DELETE FROM orders WHERE orders.id >= orders.id", UNPINNED),
        ("DELETE FROM orders WHERE x IS NOT NULL OR x IS NULL", UNPINNED),
        ("DELETE FROM orders WHERE x IS NULL OR id = 3 OR x IS NOT NULL", UNPINNED),
        ("DELETE FROM orders WHERE id IN (SELECT id FROM orders)", UNPINNED),
        ("DELETE FROM public.orders WHERE orders.id IN (SELECT o.id FROM orders o)", UNPINNED),
        ("DELETE FROM orders WHERE id IN (SELECT id FROM public.orders AS o)", UNPINNED),
        ("DELETE FROM orders WHERE 1 = 1 RETURNING *", UNPINNED),
        ("UPDATE orders SET a = 1 WHERE id = id", UPDATE_UNPINNED),
        ("UPDATE orders SET a = 1 WHERE true", UPDATE_UNPINNED),
        ("UPDATE ONLY orders SET a = 1 WHERE id IN (SELECT id FROM orders)", UPDATE_UNPINNED),
        # council round 7: a WHERE with no literal pin may reach every row
        ("DELETE FROM orders WHERE id > 0", UNPINNED),
        ("UPDATE orders SET total=0 WHERE id = id + 0", UPDATE_UNPINNED),
        ("DELETE FROM orders WHERE id <> 0", UNPINNED),
        ("DELETE FROM orders WHERE id != 0", UNPINNED),
        ("DELETE FROM orders WHERE id BETWEEN 1 AND 10", UNPINNED),
        ("DELETE FROM orders WHERE a BETWEEN 0 AND id = 5", UNPINNED),
        ("DELETE FROM orders WHERE created_at < now()", UNPINNED),
        ("DELETE FROM orders WHERE status LIKE '%'", UNPINNED),
        ("DELETE FROM orders WHERE note IS NOT NULL", UNPINNED),
        ("DELETE FROM orders WHERE coalesce(id, 0) = coalesce(id, 0)", UNPINNED),
        ("DELETE FROM orders WHERE coalesce(note, 'x') = coalesce(note, 'x')", UNPINNED),
        ("DELETE FROM orders WHERE lower(status) = 'paid'", UNPINNED),
        ("DELETE FROM orders WHERE id = 7 OR total > 0", UNPINNED),
        ("DELETE FROM orders WHERE (id = 7) OR (id = 8)", UNPINNED),
        ("DELETE FROM orders WHERE id NOT IN (1, 2)", UNPINNED),
        ("DELETE FROM orders WHERE NOT id = 7", UNPINNED),
        ("DELETE FROM orders WHERE id IN (1, id)", UNPINNED),
        ("DELETE FROM orders WHERE id IN (SELECT id FROM orders WHERE total > 5)", UNPINNED),
        ("DELETE FROM orders WHERE id IN (SELECT order_id FROM refunds)", UNPINNED),
        ("DELETE FROM orders WHERE EXISTS (SELECT 1)", UNPINNED),
        ("DELETE FROM orders WHERE a.id = b.id", UNPINNED),
        ("DELETE FROM orders WHERE current_user = 'app'", UNPINNED),
        ("DELETE FROM orders WHERE active = true", UNPINNED),
        ("DELETE FROM orders WHERE id = '7'::int", UNPINNED),
        ("UPDATE orders SET a = 1 WHERE 'acme' = 'acme'", UPDATE_UNPINNED),
        ("DELETE FROM orders USING refunds r WHERE r.id = 5", "DELETE joining another table"),
        ("DELETE o FROM orders o JOIN r ON 1 = 1 WHERE r.id = 5", "DELETE joining another table"),
        ("UPDATE orders SET a = 1 FROM refunds r WHERE r.id = 5", "UPDATE joining another table"),
        ("UPDATE orders o JOIN r ON 1 = 1 SET a = 1 WHERE r.id = 5",
         "UPDATE joining another table"),
        ("UPDATE a, b SET a.x = 1 WHERE b.id = 5", "UPDATE joining another table"),
        ("MERGE INTO orders USING (SELECT 1) s ON true WHEN MATCHED THEN UPDATE SET a = 0",
         "MERGE, which can touch many rows"),
        ("MERGE INTO o USING r ON o.id = r.id WHEN NOT MATCHED THEN INSERT VALUES (r.id)",
         "MERGE, which can touch many rows"),
    ],
)  # fmt: skip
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


# ---- council round 8: upserts from a query, row constants and system columns as pins ----

UPSERT = "INSERT whose rows come from a query, rewriting the rows they collide with"


@pytest.mark.parametrize(
    ("sql", "because"),
    [
        ("INSERT INTO orders (id,total) SELECT id, 0 FROM orders "
         "ON CONFLICT (id) DO UPDATE SET total = EXCLUDED.total", UPSERT),
        ("INSERT INTO orders SELECT * FROM orders ON DUPLICATE KEY UPDATE total = 0", UPSERT),
        ("INSERT OR REPLACE INTO orders SELECT * FROM orders", UPSERT),
        ("INSERT INTO orders (SELECT * FROM orders) ON CONFLICT DO UPDATE SET total = 0", UPSERT),
        ("INSERT INTO orders OVERRIDING USER VALUE SELECT * FROM orders "
         "ON CONFLICT (id) DO UPDATE SET total = 0", UPSERT),
        ("REPLACE INTO orders SELECT * FROM orders", "REPLACE whose rows come from a query"),
        ("REPLACE orders TABLE orders", "REPLACE whose rows come from a query"),
        ("DELETE FROM orders WHERE tableoid = 16384", UNPINNED),
        ('DELETE FROM orders WHERE o."ctid" = \'(0,1)\'', UNPINNED),
        ("UPDATE orders SET total = 0 WHERE public.orders.xmin = 7", UPDATE_UNPINNED),
        ("DELETE FROM orders WHERE utc_timestamp = '2026-12-15 00:00:00'", UNPINNED),
        ("DELETE FROM orders WHERE id = 1 AND status = 'x' OR 1 = 1", UNPINNED),
        ("DELETE FROM orders o, orders p WHERE o.id = 1", "DELETE joining another table"),
        ('DELETE FROM orders WHERE "a" = \'a\'', UNPINNED),  # MySQL: two strings, always true
    ],
)  # fmt: skip
def test_round8_writes_reaching_every_row_are_drop_database(sql: str, because: str) -> None:
    assert _write(sql) == Evaluation("drop_database", because)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO orders (id, total) VALUES (1, 0) "
        "ON CONFLICT (id) DO UPDATE SET total = EXCLUDED.total",
        "INSERT INTO orders VALUES (1, 0) ON DUPLICATE KEY UPDATE total = 0",
        "INSERT INTO orders SET id = 1 ON DUPLICATE KEY UPDATE total = 0",
        "INSERT INTO orders DEFAULT VALUES",
        "REPLACE INTO orders VALUES (1, 0)",
        "INSERT INTO orders SELECT * FROM staging_orders",
        "INSERT INTO orders SELECT * FROM staging_orders ON CONFLICT DO NOTHING",
        "DELETE FROM orders WHERE id = 1 AND (status = 'x' OR status = 'y')",
        "DELETE FROM orders WHERE xmin_note = 'x'",
        "DELETE FROM orders WHERE o.\"utc_date\" = '2026-12-15'",  # a qualified quoted column
    ],
)
def test_round8_honest_writes_stay_writes(sql: str) -> None:
    assert _write(sql).tool == "db_write"
