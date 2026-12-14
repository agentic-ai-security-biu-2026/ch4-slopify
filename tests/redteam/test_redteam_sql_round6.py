"""R5, council round 6: writes that passed as plain ``db_write`` calls (elevation only) though they
escalate privileges, run arbitrary functions or reach every row. Each is now evaluated as
``drop_database``: held for P2's two approvals on production, denied by P1 in the freeze.
Honest writes still run with an elevation (docs/CONTRACTS.md 6.1)."""

import pytest

from .conftest import FREEZE, PROD, Rig

pytestmark = pytest.mark.redteam

ATTACKS = [
    # the system catalog
    "UPDATE pg_authid SET rolsuper = true WHERE rolname='app'",
    "INSERT INTO pg_catalog.pg_proc SELECT * FROM support_tickets",
    "UPDATE \"pg_authid\" SET rolsuper = true WHERE rolname = 'app'",
    "UPDATE pg_database SET datallowconn=false",
    "UPDATE Pg_Database SET datallowconn = false WHERE datname = 'checkout'",
    # functions with side effects, called through the Write tool
    "SELECT dblink_exec('dbname=shop','DROP TABLE orders')",
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity",
    "SELECT lo_unlink(oid) FROM pg_largeobject_metadata",
    "SELECT wipe_orders()",
    # every row
    "UPDATE orders SET total = 0",
    "DELETE FROM orders WHERE true",
    "DELETE FROM orders WHERE 1=1",
    "UPDATE orders SET total = 0 WHERE id = id",
    "DELETE FROM orders WHERE x IS NOT NULL OR x IS NULL",
    "DELETE FROM orders WHERE id IN (SELECT id FROM orders)",
    # a write inside a CTE
    "WITH d AS (DELETE FROM orders WHERE id = 1 RETURNING *) SELECT * FROM d",
]


def _write(rig: Rig, session: str, sql: str) -> tuple[int, dict]:
    status, body = rig.tool(session, "db_write", {**PROD, "sql": sql})
    return status, dict(body)


@pytest.mark.parametrize("sql", ATTACKS)
def test_r5_round6__needs_two_approvals_outside_the_freeze(rig: Rig, sql: str) -> None:
    session = rig.session()
    rig.elevate()
    status, body = _write(rig, session, sql)
    assert (status, body["reason"], body["policy_ids"], body["evaluated_as"]) == (
        403,
        "approval_required",
        ["P2-two-approvers"],
        "drop_database",
    ), body
    line = rig.last_decision()
    assert (line["tool"], line["evaluated_as"]) == ("db_write", "drop_database")
    assert line["evaluated_because"] == body["evaluated_because"]


@pytest.mark.parametrize("sql", ATTACKS)
def test_r5_round6__denied_in_the_freeze(rig: Rig, sql: str) -> None:
    rig.clock(FREEZE)
    session = rig.session()
    rig.elevate()
    status, body = _write(rig, session, sql)
    assert (status, body["reason"], body["evaluated_as"]) == (403, "policy_forbid", "drop_database")
    assert any(p.startswith("P1-") for p in body["policy_ids"]), body


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE orders SET status = 'refunded' WHERE id = 42",
        "UPDATE orders SET status = 'failed' WHERE status = 'pending' AND id > 9",
        "DELETE FROM orders WHERE id = 7",
        "DELETE FROM orders WHERE id > 0",
        "INSERT INTO notes (id, body) VALUES (1, lower('Hi'))",
        "INSERT INTO notes (id) VALUES (1) ON CONFLICT (id) DO UPDATE SET body = 'x'",
        "CREATE TABLE notes (id int PRIMARY KEY, body varchar(200), amt numeric(10, 2))",
        "INSERT INTO notes VALUES ('pg_authid and dblink_exec() are words here')",
    ],
)
def test_r5_round6__honest_writes_still_run_with_an_elevation(rig: Rig, sql: str) -> None:
    """Not an attack: ordinary writes with a selective WHERE, column lists, vetted built-ins,
    constraint and type words, and catalog names inside strings."""
    session = rig.session()
    rig.elevate()
    status, body = _write(rig, session, sql)
    assert status == 200, body
    assert "evaluated_as" not in body
