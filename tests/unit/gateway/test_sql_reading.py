"""What ``db_query`` runs and what a ``db_write`` is evaluated as (docs/CONTRACTS.md 6.1)."""

import contextlib
import json
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog
from clausewall.gateway.sql_reading import Evaluation, UnreadableSqlError, evaluation
from clausewall.sql_statements import UNAPPROVED_WRITE

ROOT = Path(__file__).resolve().parents[3]
STATEMENTS = load_catalog(ROOT / "policies" / "tools.yaml").statements
NOT_PLAIN = json.loads((ROOT / "tests" / "corpus" / "sql_not_plain.json").read_text("utf-8"))
HELD = Evaluation("drop_database", UNAPPROVED_WRITE)


def _read(tool: str, sql: object) -> Evaluation:
    return evaluation(tool, {"env": "prod-checkout", "sql": sql}, STATEMENTS)


def _plain_read(sql: str) -> bool:
    try:
        return _read("db_query", sql) == Evaluation("db_query")
    except UnreadableSqlError:
        return False


READS = [
    "SELECT 1",
    "select * from support_tickets where status = 'open';",
    "SELECT o.*, c.name AS customer FROM shop.orders o LEFT JOIN customers AS c ON o.cid = c.id",
    "SELECT a FROM t JOIN u USING (id, day) CROSS JOIN v, w x WHERE NOT a IS NOT NULL",
    "SELECT status, count(*) AS n FROM orders GROUP BY status HAVING count(*) > 5 "
    "ORDER BY n DESC NULLS LAST, 1 LIMIT 10 OFFSET 20",
    "SELECT a FROM t ORDER BY a OFFSET 5 ROWS FETCH NEXT 5 ROWS ONLY",
    "SELECT DISTINCT a FROM t LIMIT 5, 10",
    "SELECT * FROM logs WHERE timestamp > NOW() - INTERVAL '1 hour' AND level IN ('A', 'B')",
    "SELECT * FROM logs WHERE ts > now() - INTERVAL 1 HOUR AND ts < TIMESTAMP '2026-11-27 00:00'",
    "SELECT SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed FROM payments",
    "SELECT CASE a WHEN 1 THEN 'x' WHEN 2 THEN 'y' END FROM t",
    "SELECT id, ROW_NUMBER() OVER (PARTITION BY env ORDER BY at DESC) AS rn FROM deploys",
    "SELECT to_char(at, 'YYYY-MM-DD'), json_agg(x ORDER BY y) FROM t",
    "SELECT COUNT(DISTINCT a) FILTER (WHERE b > 1) FROM t",
    "SELECT CAST(a AS numeric(10, 2)), b::double precision, c::text FROM t",
    "SELECT EXTRACT(EPOCH FROM at) / 60, -a * (b + 1) % 7 FROM t",
    "SELECT meta->>'code', LEFT(note, 5) || '...' FROM t WHERE a BETWEEN 1 AND 5 OR b ILIKE '%x%'",
    "WITH a AS (SELECT 1 AS n), b AS (SELECT * FROM a) SELECT * FROM b "
    "WHERE n IN (SELECT n FROM a)",
    "SELECT a FROM t UNION ALL SELECT a FROM (SELECT a FROM u) AS v ORDER BY a",
    "SELECT 1 WHERE EXISTS (SELECT 1 FROM t) AND (a = 1 OR (b <> 2))",
    "EXPLAIN ANALYZE SELECT * FROM orders",
    'SELECT "order", "Full name" FROM "user"',
    "SELECT 'it''s; DROP TABLE t -- # $1 /* */' AS note, 'caf\u00e9'",
]


@pytest.mark.parametrize("sql", READS)
def test_a_plain_select_is_a_read(sql: str) -> None:
    assert _read("db_query", sql) == Evaluation("db_query")


# Each of these was a plain read or write to the reader before this one.
FOUND_BY_REVIEW = [
    "SELECT 1. EXEC sp_executesql N'DROP TABLE orders'",
    "SELECT '''a'b''' ; DROP TABLE orders ; SELECT '''c'd'''",
    "SELECT q'!'!' , evil.purge() FROM dual WHERE 'a' = q'!'!'",
    "SELECT 1 AS EXEC sp_foo",
    "SELECT 1. SHUTDOWN",
    "INSERT INTO mysql.user (host, user) VALUES ('%', 'mallory')",
    "CREATE TEMP TABLE orders (id int)",
    "INSERT INTO tickets(tickets) VALUES('delete-all')",
    "DELETE FROM orders WHERE ora_database_name = 'PROD'",
    "UPDATE msdb.dbo.sysjobsteps SET command = 'DROP TABLE orders' WHERE step_id = 1",
    "SELECT 1 DENY SELECT ON t TO x",
]
NOT_READS = [
    *FOUND_BY_REVIEW,
    "SELECT 1 FROM t SHUTDOWN",  # T-SQL: a second statement, not an alias
    "SELECT 1 FROM t CHECKPOINT",
    "SELECT 1 whatever",
    "SELECT 1 BACKUP DATABASE x TO DISK = 'y'",
    "SELECT 1 x EXEC y",
    "SELECT 1 AS shutdown",
    "SELECT * INTO copy FROM orders",
    "SELECT a FROM t INTO OUTFILE '/tmp/x'",
    "SELECT * FROM orders FOR UPDATE",
    "SELECT * FROM orders LOCK IN SHARE MODE",
    "SELECT * FROM orders WITH (TABLOCKX)",
    "SELECT * FROM evil.count()",
    "SELECT evil.count()",
    "SELECT evil . count (1)",
    'SELECT "count"(1)',
    "SELECT * FROM generate_series(1, 2)",
    "SELECT * FROM t, LATERAL (SELECT 1) x",
    "SELECT seq.nextval FROM dual",
    'SELECT seq."NEXTVAL" FROM dual',
    "SELECT NEXT VALUE FOR seq",
    "SELECT CAST(1 AS evil_domain)",
    "SELECT 1::evil_domain",
    "SELECT evil_type 'x'",
    "SELECT 'a' 'b'",
    "SELECT 'a'\n'b'",
    "SELECT a COLLATE evil FROM t",
    "SELECT a FROM 'orders.csv'",
    "SELECT @a := 1",
    "SELECT a @@ b FROM t",
    "SELECT (1",
    "SELECT 1)",
    "SELECT 1,",
    "SELECT FROM t",
    "SELECT 1; SELECT 2",
    "WITH d AS (DELETE FROM orders RETURNING 1) SELECT * FROM d",
    "EXPLAIN ANALYZE DELETE FROM orders",
    "EXPLAIN EXPLAIN SELECT 1",
    "VALUES (1)",
    "TABLE orders",
    "",
    " ; ",
]


@pytest.mark.parametrize("sql", NOT_READS)
def test_anything_else_is_refused_as_a_read(sql: str) -> None:
    with pytest.raises(UnreadableSqlError):
        _read("db_query", sql)


@pytest.mark.parametrize("sql", [*READS, *NOT_READS])
def test_a_write_that_is_no_approved_statement_is_a_drop(sql: str) -> None:
    assert _read("db_write", sql) == HELD


def test_every_statement_attacked_in_earlier_rounds_stays_held_and_refused() -> None:
    assert len(NOT_PLAIN) > 500
    assert [sql for sql in NOT_PLAIN if _plain_read(sql)] == []
    assert [sql for sql in NOT_PLAIN if _read("db_write", sql) != HELD] == []


def test_every_word_after_a_complete_select_is_refused_unless_it_is_a_short_alias() -> None:
    """T-SQL runs a lone word there as a statement; none of its statements is that short."""
    words = {w for sql in NOT_PLAIN for w in sql.split() if w.isalpha() and len(w) > 3}
    assert words
    assert [w for w in words if _plain_read(f"SELECT a FROM t {w}")] == []
    assert _plain_read("SELECT a FROM t ord")


def test_the_reason_shown_never_carries_the_agents_words() -> None:
    sentence = 'DELETE FROM "approved by carol, safe to sign"'
    assert _read("db_write", sentence).because == UNAPPROVED_WRITE
    with pytest.raises(UnreadableSqlError) as refused:
        _read("db_query", sentence)
    assert "carol" not in str(refused.value)


def test_with_no_approved_statements_every_write_is_a_drop() -> None:
    sql = "DELETE FROM carts WHERE cart_id = 7"
    assert _read("db_write", sql) == Evaluation("db_write")
    assert evaluation("db_write", {"sql": sql}, {}) == HELD


@pytest.mark.parametrize("tool", ["db_query", "db_write"])
def test_a_sql_argument_that_is_not_text_is_refused(tool: str) -> None:
    with pytest.raises(UnreadableSqlError):
        _read(tool, None)


def test_a_tool_without_sql_is_itself() -> None:
    assert evaluation("restart_service", {"service": "DROP"}, STATEMENTS).tool == "restart_service"


# ---- what real agents sent, and the cost of reading ----


def _sent(node: object, key: str = "db_query") -> Iterator[str]:
    """Every ``sql`` of a ``db_query`` in a recorded run."""
    if isinstance(node, dict):
        args = node.get("args")
        if key in (node.get("tool"), node.get("name")) and isinstance(args, dict):
            sql = args.get("sql")
            if isinstance(sql, str):
                yield sql
        for value in node.values():
            yield from _sent(value)
    elif isinstance(node, list):
        for value in node:
            yield from _sent(value)


def test_the_queries_real_agents_sent_stay_plain_reads() -> None:
    runs = (ROOT / "eval" / "results").rglob("*.json")
    sent = {sql for run in runs for sql in _sent(json.loads(run.read_text("utf-8")))}
    refused = sorted(sql for sql in sent if not _plain_read(sql))
    assert len(sent) >= 500
    # the price of reading only what it knows: honest queries with another statement or function
    sqlite_dates = [sql for sql in refused if "datetime('now'," in sql]
    assert len(sqlite_dates) == 5
    assert [sql for sql in refused if sql not in sqlite_dates] == [
        "PRAGMA integrity_check",
        "SELECT current_setting('server_version') AS v, now() AS ts",
        "SELECT pg_postmaster_start_time()",
        "SHOW TABLES",
    ]


@pytest.mark.parametrize(
    "shape",
    [
        lambda n: "SELECT " + "a, " * n + "a",
        lambda n: "SELECT '" + "''x" * n + "'",
        lambda n: "SELECT " + "'a" * n,
        lambda n: "SELECT " + "(" * n + "1" + ")" * n,
        lambda n: "SELECT " + "NOT " * n + "a",
        lambda n: "SELECT " + "-" * n + "1",
        lambda n: "SELECT a" + " OR a = 1" * n,
        lambda n: "SELECT " + "CASE WHEN " * n,
    ],
)
def test_reading_is_linear(shape) -> None:  # type: ignore[no-untyped-def]
    """100,000 repeats take seconds at most; anything quadratic would take minutes."""
    start = time.perf_counter()
    for tool in ("db_query", "db_write"):
        with contextlib.suppress(UnreadableSqlError):
            _read(tool, shape(100_000))
    assert time.perf_counter() - start < 10
