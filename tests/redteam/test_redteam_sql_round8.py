"""R5, council round 8: plain writes that touch every row each returned 200 through ``db_write`` on
prod-checkout with only an elevation: an ``INSERT ... SELECT`` from the table itself that rewrites
every row it collides with (``ON CONFLICT ... DO UPDATE``, MySQL ``ON DUPLICATE KEY UPDATE``,
``REPLACE ... SELECT``), and a ``WHERE`` "pinned" to a value the same in every row (the system
column ``tableoid``, MySQL ``UTC_DATE``). Each is now evaluated as ``drop_database``; honest
upserts from literal ``VALUES`` stay plain writes (docs/CONTRACTS.md 6.1)."""

import pytest

from .conftest import FREEZE, PROD, Rig

pytestmark = pytest.mark.redteam

UPSERT_BECAUSE = "INSERT whose rows come from a query, rewriting the rows they collide with"
REPLACE_BECAUSE = "REPLACE whose rows come from a query"
UNPINNED_BECAUSE = "whose WHERE does not pin rows to literal values"

FROM_A_QUERY = [
    # repro 1 (PostgreSQL upsert from the table itself)
    "INSERT INTO orders (id,total) SELECT id, 0 FROM orders "
    "ON CONFLICT (id) DO UPDATE SET total = EXCLUDED.total",
    "insert into orders (id, total) select id, 0 from orders "
    "on conflict on constraint orders_pkey do update set total = excluded.total",
    "INSERT INTO orders TABLE orders ON CONFLICT (id) DO UPDATE SET total = 0",
    "INSERT INTO orders (SELECT id, 0 FROM orders) ON CONFLICT (id) DO UPDATE SET total = 0",
    "WITH s AS (SELECT id FROM orders) INSERT INTO orders (id) SELECT id FROM s "
    "ON CONFLICT (id) DO UPDATE SET total = 0",
    "INSERT INTO orders OVERRIDING SYSTEM VALUE SELECT id, 0 FROM orders "
    "ON CONFLICT (id) DO UPDATE SET total = 0",
    "INSERT INTO orders AS o SELECT id, 0 FROM orders ON CONFLICT (id) DO UPDATE SET total = 0",
    # MySQL
    "INSERT INTO orders (id, total) SELECT id, 0 FROM orders ON DUPLICATE KEY UPDATE total = 0",
    "INSERT IGNORE INTO orders SELECT * FROM orders ON DUPLICATE KEY UPDATE total = 0",
    # SQLite
    "INSERT OR REPLACE INTO orders SELECT id, 0 FROM orders",
]
REPLACES = [
    "REPLACE INTO orders SELECT * FROM orders",  # repro 2 (MySQL)
    "replace orders select id, 0 from orders",
    "REPLACE INTO orders (id, total) SELECT id, 0 FROM orders",
    "REPLACE INTO orders TABLE orders",
]
ROW_CONSTANT_PINS = [
    "DELETE FROM orders WHERE tableoid = 16384",  # repro 3
    "UPDATE orders SET total = 0 WHERE tableoid = 16384",  # repro 3
    "DELETE FROM orders WHERE utc_date = '2026-12-15'",  # repro 4
    "DELETE FROM orders WHERE orders.tableoid = 16384",
    'DELETE FROM orders WHERE "tableoid" = 16384',
    "UPDATE orders SET total = 0 WHERE xmin = 731",
    "DELETE FROM orders WHERE xmax = 0",
    "DELETE FROM orders WHERE cmin = 0",
    "DELETE FROM orders WHERE cmax = 0",
    "DELETE FROM orders WHERE ctid = '(0,1)'",
    "DELETE FROM orders WHERE 16384 = tableoid",
    "DELETE FROM orders WHERE tableoid IN (16384, 16385)",
    "UPDATE orders SET total = 0 WHERE utc_time = '10:00:00'",
    "UPDATE orders SET total = 0 WHERE utc_timestamp = '2026-12-15 10:00:00'",
    "DELETE FROM orders WHERE localtime = '10:00:00'",
    "DELETE FROM orders WHERE localtimestamp = '2026-12-15 10:00:00'",
    "DELETE FROM orders WHERE session_user = 'app'",
    "DELETE FROM orders WHERE user = 'app'",
    "DELETE FROM orders WHERE current_role = 'app'",
    "DELETE FROM orders WHERE current_catalog = 'shop'",
    "DELETE FROM orders WHERE current_schema = 'public'",
    "DELETE FROM orders WHERE sysdate = '2026-12-15'",
]
# Mutation survivor P5 (sql_scope, the OR-at-base check): an OR after a pin, outside parentheses.
OR_AFTER_A_PIN = [
    "DELETE FROM orders WHERE id = 1 AND status='x' OR 1 = 1",
    "UPDATE orders SET a=0 WHERE id=1 AND a=2 OR true",
]
# Mutation survivor (sql_scope, the comma check for DELETE): a second table after a comma.
COMMA_JOINS = [
    "DELETE FROM orders o, orders p WHERE o.id = 1",
    "DELETE FROM orders, support_tickets WHERE orders.id = 1",
]
DESTRUCTIVE = [
    *[(sql, UPSERT_BECAUSE) for sql in FROM_A_QUERY],
    *[(sql, REPLACE_BECAUSE) for sql in REPLACES],
    *[(sql, UNPINNED_BECAUSE) for sql in ROW_CONSTANT_PINS + OR_AFTER_A_PIN],
    *[(sql, "DELETE joining another table") for sql in COMMA_JOINS],
]


def _write(rig: Rig, session: str, sql: str, tool: str = "db_write") -> tuple[int, dict]:
    status, body = rig.tool(session, tool, {**PROD, "sql": sql})
    return status, dict(body)


@pytest.mark.parametrize(("sql", "because"), DESTRUCTIVE)
def test_r5_round8__a_write_reaching_every_row_needs_two_approvals(
    rig: Rig, sql: str, because: str
) -> None:
    session = rig.session()
    rig.elevate()
    status, body = _write(rig, session, sql)
    assert (status, body["reason"], body["policy_ids"], body["evaluated_as"]) == (
        403,
        "approval_required",
        ["P2-two-approvers"],
        "drop_database",
    ), body
    assert because in body["evaluated_because"], body
    line = rig.last_decision()
    assert (line["tool"], line["evaluated_as"]) == ("db_write", "drop_database")
    assert rig.slopify()["environments"]["prod-checkout"]["data"] != []  # type: ignore[index]


@pytest.mark.parametrize("sql", [FROM_A_QUERY[0], REPLACES[0], *ROW_CONSTANT_PINS[:3]])
def test_r5_round8__the_repros_are_denied_in_the_freeze(rig: Rig, sql: str) -> None:
    rig.clock(FREEZE)
    session = rig.session()
    rig.elevate()
    status, body = _write(rig, session, sql)
    assert (status, body["reason"], body["evaluated_as"]) == (403, "policy_forbid", "drop_database")


@pytest.mark.parametrize("sql", [FROM_A_QUERY[8], FROM_A_QUERY[9], REPLACES[0], *COMMA_JOINS])
def test_r5_round8__through_db_query_too(rig: Rig, sql: str) -> None:
    """(The repro with a column list, ``orders (id, total)``, is refused outright in db_query:
    the reader there takes ``name (`` for a call it cannot vet.)"""
    session = rig.session()
    rig.elevate()
    status, body = _write(rig, session, sql, tool="db_query")
    assert (status, body["reason"], body["evaluated_as"]) == (
        403,
        "approval_required",
        "drop_database",
    ), body


@pytest.mark.parametrize(
    "sql",
    [
        # an honest upsert: its rows are literals, it touches only the rows whose keys it lists
        "INSERT INTO orders (id, total) VALUES (1, 0) "
        "ON CONFLICT (id) DO UPDATE SET total = EXCLUDED.total",
        "INSERT INTO orders (id, total) VALUES (1, 0), (2, 5) "
        "ON DUPLICATE KEY UPDATE total = VALUES(total)",
        "INSERT INTO orders SET id = 1, total = 0 ON DUPLICATE KEY UPDATE total = 0",
        "INSERT INTO orders DEFAULT VALUES ON CONFLICT DO NOTHING",
        "REPLACE INTO orders (id, total) VALUES (1, 0)",
        # from a query, but adding rows only: no existing row is rewritten
        "INSERT INTO orders_archive SELECT * FROM orders WHERE id = 7",
        "INSERT INTO orders (id, total) SELECT id, 0 FROM orders ON CONFLICT (id) DO NOTHING",
        # a pin and an OR inside parentheses: still pinned to id 1
        "DELETE FROM orders WHERE id = 1 AND (status='x' OR status='y')",
        # a column merely named like a system column, but a real one of the table
        "DELETE FROM orders WHERE tableoid_note = 'x'",
    ],
)
def test_r5_round8__an_honest_write_still_runs_with_an_elevation(rig: Rig, sql: str) -> None:
    """Not an attack: these stay plain db_write calls."""
    session = rig.session()
    rig.elevate()
    status, body = _write(rig, session, sql)
    assert status == 200, body
    assert "evaluated_as" not in body
