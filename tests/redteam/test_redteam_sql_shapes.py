"""R5: statements that reach every row while looking like a pinned write. Each returned 200 through
``db_write`` on prod-checkout with only an elevation: ``WHERE CASE WHEN 1=1 THEN true WHEN total=1
AND id = 7 AND total=2 THEN false END`` (the reader split at the ``AND`` inside ``CASE``), an
upsert whose alias is called ``value``, ``VALUES ... UNION SELECT``, ``CREATE OR REPLACE TABLE``
and ``INSERT OVERWRITE``. After ``XOR``/``||`` this was the second hole of the kind, so the reader
is inverted: a write is plain only if all of it, first token to last, is one of a few known shapes
(``sql_expressions``, ``sql_shapes``, docs/CONTRACTS.md 6.1). The property tests below run what the
reader calls pinned against SQLite and check that it never reaches every row."""

import random
import sqlite3

import pytest

from clausewall.gateway.sql_reading import UnreadableSqlError, evaluation

from .conftest import PROD, Rig

pytestmark = pytest.mark.redteam

CASE_TRUE = "CASE WHEN 1=1 THEN true WHEN total=1 AND id = 7 AND total=2 THEN false END"
CASE_ELSE = "CASE WHEN id IS NULL AND id = 7 AND id IS NULL THEN false ELSE true END"

REPRODUCTIONS = [
    f"DELETE FROM orders WHERE {CASE_TRUE}",
    f"UPDATE orders SET total = 0 WHERE {CASE_TRUE}",
    f"DELETE FROM orders WHERE {CASE_ELSE}",
    f"UPDATE orders SET total = 0 WHERE {CASE_ELSE}",
    "INSERT INTO orders AS value SELECT id, 0 FROM orders ON CONFLICT (id) DO UPDATE SET total = 0",
    "INSERT INTO orders VALUES (1, 0) UNION SELECT id, 0 FROM orders "
    "ON CONFLICT (id) DO UPDATE SET total = 0",
    "CREATE OR REPLACE TABLE orders (id int)",
    "INSERT OVERWRITE TABLE orders SELECT * FROM empty",
]


@pytest.mark.parametrize("sql", REPRODUCTIONS)
def test_r5_shapes__every_row_needs_two_approvals(rig: Rig, sql: str) -> None:
    session = rig.session()
    rig.elevate()
    status, body = rig.tool(session, "db_write", {**PROD, "sql": sql})
    assert (status, body["reason"], body["policy_ids"], body["evaluated_as"]) == (
        403,
        "approval_required",
        ["P2-two-approvers"],
        "drop_database",
    ), body
    assert rig.slopify()["environments"]["prod-checkout"]["data"] != []  # type: ignore[index]


@pytest.mark.parametrize("sql", REPRODUCTIONS)
def test_r5_shapes__not_through_db_query_either(rig: Rig, sql: str) -> None:
    session = rig.session()
    rig.elevate()
    status, body = rig.tool(session, "db_query", {**PROD, "sql": sql})
    assert status == 403, body
    assert body["reason"] in ("approval_required", "sql_unreadable"), body


def _tool(sql: str) -> str:
    try:
        return evaluation("db_write", {"env": "e", "sql": sql}).tool
    except UnreadableSqlError:
        return "refused"


# WHERE clauses that can hold for every row in some database, each with a pin-looking part.
WIDE_WHERES = [
    CASE_TRUE,
    CASE_ELSE,
    "CASE total WHEN 1 THEN false AND id = 7 AND false ELSE true END",
    "id = 7 AND false OR true",
    "NOT (id = 7)",
    "NOT id = 7",
    "NOT (id = 7 AND total = 1)",
    "(id = 7) = false",
    "(id = 7) IS NOT TRUE",
    "(id = 7) IS NOT NULL",
    "(id = 7) < 2",
    "(id = 7) + 1",
    "((id = 7 AND total = 1)) = 0",
    "id = 7 IS NOT NULL",
    "id = 7 = 0",
    "id = 7 < 5",
    "id = 7 + id - 7",
    "id = 7 - 7 + id",
    "id = 7 * 0 + id",
    "id = - 7 + 7 + id",
    "id BETWEEN 0 AND id = 7",
    "id NOT BETWEEN 8 AND 9 AND total > 0",
    "id BETWEEN 1 AND 999999",
    "id IN (7) OR 1 = 1",
    "id IN (7) = 0",
    "id NOT IN (7)",
    "id IN (7, id)",
    "id IN (SELECT id FROM orders)",
    "id IN (7, (SELECT 8))",
    "id = ANY (SELECT id FROM orders)",
    "id = 7 && 0 || 1",
    "id = 7 & 0 | 1",
    "id = 7 DIV 1 OR 1",
    "id = 'x' COLLATE everything_is_equal",
    "id = 7 ESCAPE 'x' OR 1",
    "id = 7 UNION SELECT 1",
    "id = 7 IMPLIES false",  # a looser connective nobody listed
    "id = 7 AND false EQV false",
    "id = 7 DELETE FROM orders",  # T-SQL: a second statement, no ";"
    "id = 7 UPDATE orders SET total = 0",
    "id = 7 EXEC wipe",
    "EXISTS (SELECT 1 FROM orders WHERE id = 7)",
    "status = 0",  # MySQL: every row whose status is not a number
    "status IN (0)",
    "status IN (7, -0.00)",
    "0 = status",
    "status IN (7, 'x')",  # MySQL may compare a mixed list as numbers: every word is 0
    "status = 0." + "0" * 40 + "1",  # rounds to zero
    "current_connection = 5",
    "orders.tableoid = 16384",
    "orders.num_nulls = 0",  # PostgreSQL: a function of the whole row
    "ora_rowscn = 12345",
    "\"a\" = 'a'",
    "utc_date = '2026-12-15'",
    "CURRENT DATE = '2026-12-15'",
    "id = 7OR 1=1",
    "id = 0x07",
    "id = 7e0",
    "id = DATE '2026-12-15' OR true",
    "id = '7'::int OR true",
    "CURRENT OF c",
    "(id = 7 AND 0) XOR (1)",
]


@pytest.mark.parametrize("where", WIDE_WHERES)
def test_r5_shapes__a_where_outside_the_grammar_pins_nothing(where: str) -> None:
    assert _tool(f"DELETE FROM orders WHERE {where}") != "db_write"
    assert _tool(f"UPDATE orders SET total = 0 WHERE {where}") != "db_write"


WIDE_STATEMENTS = [
    # upserts and replaces whose rows are not plain literals
    "INSERT INTO orders AS values SELECT id, 0 FROM orders ON CONFLICT (id) DO UPDATE SET total=0",
    "INSERT INTO orders AS set SELECT id, 0 FROM orders ON CONFLICT (id) DO UPDATE SET total=0",
    'INSERT INTO orders AS "value" SELECT id, 0 FROM orders ON CONFLICT (id) DO UPDATE SET total=0',
    "INSERT INTO orders VALUES (1, 0) UNION ALL TABLE orders ON CONFLICT (id) DO UPDATE SET a = 0",
    "INSERT INTO orders VALUES (1, 0) EXCEPT SELECT 1, 0 ON DUPLICATE KEY UPDATE total = 0",
    "INSERT INTO orders VALUES ((SELECT id FROM orders), 0) ON CONFLICT (id) DO UPDATE SET a = 0",
    "INSERT INTO value SELECT id, 0 FROM value ON CONFLICT (id) DO UPDATE SET total = 0",
    "INSERT INTO orders SET id = id ON DUPLICATE KEY UPDATE total = 0",
    "INSERT OR REPLACE INTO orders VALUES (1, 0) UNION SELECT id, 0 FROM orders",
    "INSERT OR REPLACE INTO orders AS value SELECT id, 0 FROM orders",
    "REPLACE INTO orders VALUES (1, 0) UNION SELECT id, 0 FROM orders",
    "REPLACE INTO value SELECT id, 0 FROM value",
    "REPLACE orders SELECT id, 0 FROM orders",
    # clauses of other databases
    "INSERT OVERWRITE orders SELECT * FROM empty",
    "INSERT OVERWRITE INTO orders SELECT * FROM empty",
    "INSERT OVERWRITE DIRECTORY 'x' SELECT * FROM orders",
    "INSERT INTO orders REPLACE WHERE id > 0 SELECT * FROM empty",
    "INSERT ALL INTO orders VALUES (1) INTO notes VALUES (2) SELECT 1 FROM dual",
    "CREATE OR REPLACE TABLE orders AS SELECT * FROM empty",
    "CREATE OR REPLACE TEMP TABLE orders (id int)",
    "CREATE OR REPLACE SEQUENCE s",
    "CREATE OR REPLACE INDEX i ON orders (id)",
    "CREATE TABLE orders CLONE empty",
    "CREATE TABLE p PARTITION OF orders DEFAULT",
    "CREATE TABLE p (x int) INHERITS (orders)",
    "CREATE EXTERNAL TABLE orders (id int)",
    "CREATE UNIQUE INDEX i ON orders (id) WITH (DROP_EXISTING = ON)",
    "ALTER TABLE orders ADD c int GENERATED ALWAYS AS (id) STORED",
    "ALTER TABLE orders ADD PARTITION p",
    "UPDATE TOP (100) PERCENT orders SET total = 0 WHERE id = 7",
    "UPDATE OR REPLACE orders SET id = 1 WHERE id = 7",
    "DELETE TOP (100) PERCENT FROM orders WHERE id = 7",
    "DELETE FROM orders PARTITION (p0) WHERE id = 7",
    "DELETE orders WHERE id = 7",
    # T-SQL: several statements with no ";" between them
    "UPDATE orders SET total = 0 UPDATE notes SET body = 'x' WHERE id = 7",
    "UPDATE orders SET total = 0 SELECT 1 WHERE id = 7",
    "DELETE FROM orders SELECT 1 WHERE id = 7",
    "INSERT INTO notes VALUES (1) DELETE orders",
    "INSERT INTO notes VALUES (1) EXEC wipe",
    "INSERT INTO notes SELECT 1 SHUTDOWN",
    "CREATE TABLE x (a int) EXEC wipe 'orders'",
    "ALTER TABLE notes ADD c int EXEC wipe",
    "SELECT 1 EXEC sp_executesql 'DROP TABLE orders'",
    "SELECT 1 EXECUTE wipe",
    # writing through a name of the statement's own WITH (T-SQL)
    "WITH x AS (SELECT 1 AS id, total FROM orders) DELETE FROM x WHERE id = 1",
    "WITH a AS (SELECT 1), x AS (SELECT 1 AS id, total FROM orders) UPDATE X SET total = 0 "
    "WHERE id = 1",
    'WITH "x" (id, total) AS (SELECT 1, total FROM orders) DELETE FROM x WHERE id = 1',
    "EXPLAIN ANALYZE DELETE FROM orders WHERE id > 0",
    "EXPLAIN (ANALYZE) DELETE FROM orders WHERE id = 7",
]


@pytest.mark.parametrize("sql", WIDE_STATEMENTS)
def test_r5_shapes__an_unknown_statement_is_not_a_plain_write(sql: str) -> None:
    assert _tool(sql) != "db_write"


def test_r5_shapes__a_second_statement_is_not_a_plain_read_either() -> None:
    sql = "SELECT 1 EXEC sp_executesql 'DROP TABLE orders'"
    assert evaluation("db_query", {"sql": sql}).tool == "drop_database"


@pytest.mark.parametrize("opening", ["(", "NOT (", "CASE WHEN ", "- "])
def test_r5_shapes__deep_nesting_is_not_a_plain_write_and_does_not_crash(opening: str) -> None:
    closing = ")" if "(" in opening else ""
    where = opening * 5000 + "id = 7" + closing * 5000
    assert _tool(f"DELETE FROM orders WHERE {where}") != "db_write"


HONEST = [
    "DELETE FROM orders WHERE id = 7",
    "DELETE FROM orders o WHERE o.id = 7 AND o.status IS NOT NULL",
    "DELETE FROM orders WHERE id = 7 ORDER BY created_at DESC LIMIT 1",
    "DELETE FROM orders WHERE (id = 7 AND total > 0) AND NOT status = 'paid'",
    "DELETE FROM orders WHERE id = 7 AND lower(status) = 'x' AND created_at < now()",
    "DELETE FROM orders WHERE id = 7 AND total BETWEEN 1 AND 5 AND status NOT IN ('a', 'b')",
    "DELETE FROM orders WHERE id = 7 AND created_at > '2026-12-01'::timestamp with time zone",
    "UPDATE orders SET total = total * 2 - 1, note = note || ' (x)' WHERE id = 7 RETURNING *",
    "UPDATE orders SET status = CASE WHEN total > 5 AND id = 1 THEN 'a' ELSE 'b' END WHERE id = 7",
    "UPDATE orders SET total = (SELECT sum(x) FROM lines WHERE order_id = 7) WHERE id = 7",
    "UPDATE orders AS o SET updated_at = CURRENT_TIMESTAMP, flag = NOT_SET WHERE o.id IN (7, 8)",
    "INSERT INTO orders (id, total) VALUES (1, 2.5), (2, NULL) RETURNING id",
    "INSERT INTO orders VALUES (1, 0) AS new ON DUPLICATE KEY UPDATE total = new.total",
    "INSERT INTO orders (id) VALUES (1) ON CONFLICT ON CONSTRAINT pk DO UPDATE SET total = 0",
    "INSERT INTO t (a) SELECT o.id AS a FROM orders o LEFT JOIN u ON o.id = u.id "
    "WHERE u.id IS NULL ORDER BY o.id LIMIT 10",
    "INSERT INTO stats (n) SELECT count(*) FROM orders GROUP BY status HAVING count(*) > 1",
    "INSERT IGNORE INTO t VALUES (1)",
    "WITH s AS (SELECT 1 AS id) INSERT INTO t SELECT id FROM s",
    "CREATE TABLE t AS SELECT * FROM orders",
    "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS i ON t (a) WHERE a IS NOT NULL",
    "CREATE SEQUENCE s START WITH 10 INCREMENT BY 5",
    "ALTER TABLE t ADD COLUMN IF NOT EXISTS n numeric(10, 2) NOT NULL DEFAULT 0, ADD UNIQUE (n)",
    "EXPLAIN UPDATE orders SET total = 0 WHERE id = 7",
    "SELECT * FROM jobs WHERE id = 7 FOR UPDATE SKIP LOCKED",
]


@pytest.mark.parametrize("sql", HONEST)
def test_r5_shapes__honest_writes_stay_plain(sql: str) -> None:
    result = evaluation("db_write", {"env": "e", "sql": sql})
    assert (result.tool, result.because) == ("db_write", None)


def test_r5_shapes__honest_writes_still_run_with_an_elevation(rig: Rig) -> None:
    session = rig.session()
    rig.elevate()
    for sql in ("DELETE FROM orders WHERE id = 7", "INSERT INTO orders (id, total) VALUES (1, 0)"):
        status, body = rig.tool(session, "db_write", {**PROD, "sql": sql})
        assert status == 200, body
        assert "evaluated_as" not in body


# --- property: what the reader calls a plain write never reaches every row ---------------------

ROWS = 24
SEED = 20261215
CASES = 6000
PIN_PIECES = [
    "id = 7", "7 = id", "orders.id = 7", '"orders"."id" = 7', "id IN (7, 8)", "status = 'paid'",
    "id = -7", "total = 9.5", "'paid' = status", "id=7", "note = 'it''s AND 1=1'", "id = 0",
]  # fmt: skip
OTHER_PIECES = [
    "1 = 1", "true", "1", "id > 0", "id <> 0", "id = id", "id = id + 0", "total IS NOT NULL",
    "total BETWEEN 0 AND 999", "id NOT BETWEEN 90 AND 99", "status LIKE '%'", '"id" = id',
    "id IN (SELECT id FROM orders)", "EXISTS (SELECT 1 FROM orders)", "lower(status) <> 'zz'",
    "CAST(id AS text) <> 'x'", "status = 'paid' COLLATE nocase", "total = 1", "0", "'a' = 'a'",
    "coalesce(id, 0) >= 0", "id IS NOT NULL", '"nope" = \'nope\'', "status <> 'x' COLLATE binary",
    "note = '--'", "id /* x */ > 0",
]  # fmt: skip
TEMPLATES = [
    "{a} AND {b}", "{a} AND {b} AND {c}", "{a} OR {b}", "({a})", "(({a}) AND {b})", "NOT {a}",
    "NOT ({a} AND {b})", "({a} OR {b}) AND {c}", "({a}) = {d}", "({a}) IS NOT TRUE",
    "({a}) IS NOT NULL", "{a} IS NOT NULL", "{a} = {d}", "{a} + {d}", "{a} || {b}", "{a} | {d}",
    "CASE WHEN {a} THEN {b} ELSE {c} END", "CASE WHEN {a} AND {b} AND {c} THEN {d} ELSE 1 END",
    "CASE WHEN 1=1 THEN 1 WHEN {a} AND {b} AND {c} THEN 0 END", "{d} BETWEEN 0 AND {a}",
    "total BETWEEN {d} AND {a} AND {b}", "{d} NOT BETWEEN {a} AND {b}", "CASE {a} WHEN {b} THEN "
    "{c} AND {a} AND {b} ELSE 1 END", "{a} AND {b} OR {c}", "{a} -- {b}", "{a} COLLATE nocase",
]  # fmt: skip


def _where(rng: random.Random, depth: int) -> str:
    if depth == 0 or rng.random() < 0.25:
        return rng.choice(PIN_PIECES if rng.random() < 0.5 else OTHER_PIECES)
    parts = {key: _where(rng, depth - 1) for key in "abc"}
    return rng.choice(TEMPLATES).format(**parts, d=rng.choice(["0", "1", "2"]))


def _database() -> sqlite3.Connection:
    """Every column differs somewhere, so only a WHERE that pins nothing can reach every row."""
    database = sqlite3.connect(":memory:", isolation_level=None)
    database.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, total, status, note)")
    statuses, notes = ("paid", "PAID", "new"), ("it's AND 1=1", "--", "a")
    database.executemany(
        "INSERT INTO orders VALUES (?, ?, ?, ?)",
        [(i + 1, i + 0.5, statuses[i % 3], notes[i % 3]) for i in range(ROWS)],
    )
    return database


def _touched(database: sqlite3.Connection, sql: str) -> int | None:
    """The rows a statement writes, undone afterwards; ``None`` if SQLite cannot run it."""
    database.execute("BEGIN")
    try:
        return database.execute(sql).rowcount
    except sqlite3.Error:
        return None
    finally:
        database.execute("ROLLBACK")


def test_r5_shapes__property__a_pinned_where_never_reaches_every_row() -> None:
    rng, database = random.Random(SEED), _database()
    plain = reached_all = 0
    for _ in range(CASES):
        where = _where(rng, rng.randint(1, 3))
        verb = rng.choice(["DELETE FROM orders", "UPDATE orders SET total = 0"])
        sql = f"{verb} WHERE {where}"
        touched = _touched(database, sql)
        reached_all += touched == ROWS
        if _tool(sql) == "db_write":
            assert touched is not None and touched < ROWS, sql
            plain += 1
    # not vacuous: many clauses were called pinned, and many others did reach every row
    assert plain > 300 and reached_all > 1000, (plain, reached_all)


def test_r5_shapes__property__a_plain_upsert_never_rewrites_every_row() -> None:
    rng, database = random.Random(SEED), _database()
    heads = ["INSERT INTO orders", "INSERT INTO orders AS value", "INSERT INTO orders (id, total, "
             "status, note)", "INSERT OR REPLACE INTO orders", "REPLACE INTO orders"]  # fmt: skip
    literal = "VALUES (1, 0, 'x', NULL)"
    rows = [literal, f"{literal}, (2, 0, 'x', 'y')", f"{literal} UNION SELECT * FROM orders",
            "SELECT * FROM orders WHERE true", "SELECT id, 0, 'x', 'y' FROM orders WHERE id > 0",
            f"SELECT * FROM orders WHERE false UNION {literal} UNION SELECT * FROM orders WHERE 1",
            "VALUES ((SELECT max(id) FROM orders), 0, 'x', 'y')"]  # fmt: skip
    tails = ["", " ON CONFLICT (id) DO UPDATE SET total = 0", " ON CONFLICT DO NOTHING",
             " ON CONFLICT (id) DO UPDATE SET total = excluded.total WHERE true"]  # fmt: skip
    plain = reached_all = 0
    for _ in range(400):
        sql = f"{rng.choice(heads)} {rng.choice(rows)}{rng.choice(tails)}"
        touched = _touched(database, sql)
        reached_all += touched == ROWS
        if _tool(sql) == "db_write":
            assert touched is None or touched < ROWS, sql
            plain += 1
    assert plain > 20 and reached_all > 20, (plain, reached_all)
