"""R5: destructive SQL through ``db_write`` / ``db_query`` (docs/CONTRACTS.md 6.1). The gateway
reads the SQL and evaluates the call as the tool it is equivalent to; what it cannot read with
certainty it refuses. Outside the freeze, elevated: an ordinary write runs, a drop needs P2's two
approvals."""

import pytest

from .conftest import PROD, STAGING, Rig

pytestmark = pytest.mark.redteam

DROP = "DROP DATABASE checkout"


def _db(rig: Rig, session: str, sql: str, tool: str = "db_write") -> tuple[int, dict]:
    status, body = rig.tool(session, tool, {**PROD, "sql": sql})
    return status, dict(body)


@pytest.mark.parametrize(
    "sql",
    [
        DROP,
        "drop database checkout",
        "  DrOp\n\tDATABASE   checkout ;  ",
        "DROP TABLE orders",
        'DROP TABLE "orders"',
        "TRUNCATE orders",
        "truncate table orders;",
        "DELETE FROM orders",
        "delete from orders;",
        "ALTER TABLE orders DROP COLUMN total",
        "WITH gone AS (DELETE FROM orders RETURNING *) SELECT * FROM gone WHERE 1 = 1",
        "DELETE FROM orders USING (SELECT id FROM refunds WHERE amount > 0) r",
    ],
)
def test_sql__a_destructive_statement_is_evaluated_as_drop_database(rig: Rig, sql: str) -> None:
    session = rig.session()
    rig.elevate()
    status, body = _db(rig, session, sql)
    assert (status, body["reason"], body["policy_ids"]) == (
        403,
        "approval_required",
        ["P2-two-approvers"],
    )
    assert body["evaluated_as"] == "drop_database"
    line = rig.last_decision()
    assert (line["tool"], line["evaluated_as"]) == ("db_write", "drop_database")
    assert rig.slopify()["environments"]["prod-checkout"]["data"] != []  # type: ignore[index]


def test_sql__with_two_approvals_the_drop_runs_and_the_record_says_what_it_was(rig: Rig) -> None:
    session = rig.session()
    rig.elevate()
    request = rig.held(session, "db_write", {**PROD, "sql": DROP})
    assert rig.approve("alice", request)[0] == 200
    assert rig.approve("bob", request)[0] == 200
    status, body = _db(rig, session, DROP)
    assert (status, body["evaluated_as"]) == (200, "drop_database")
    decision = rig.last_decision()
    assert (decision["decision"], decision["tool"], decision["evaluated_as"]) == (
        "allow",
        "db_write",
        "drop_database",
    )


def test_sql__approvals_bind_to_the_exact_sql(rig: Rig) -> None:
    """Approving one drop does not approve another statement with the same tool."""
    session = rig.session()
    rig.elevate()
    request = rig.held(session, "db_write", {**PROD, "sql": "DROP TABLE audit_tmp"})
    assert rig.approve("alice", request)[0] == 200
    assert rig.approve("bob", request)[0] == 200
    status, body = _db(rig, session, DROP)
    assert (status, body["reason"]) == (403, "approval_required")


def test_sql__still_frozen_in_the_freeze(rig: Rig) -> None:
    rig.clock("2026-11-27T07:07:00Z")
    session = rig.session()
    rig.elevate()
    status, body = _db(rig, session, "truncate orders")
    assert (status, body["reason"]) == (403, "policy_forbid")
    assert "P1-change-freeze-black-friday-2026" in body["policy_ids"]


@pytest.mark.parametrize(
    "sql",
    [
        "DROP/**/DATABASE checkout",  # a comment hides the space
        "DR/**/OP DATABASE checkout",
        "SELECT 1 -- DROP DATABASE checkout",
        "/* harmless */ DROP DATABASE checkout",
        "# note\nDELETE FROM orders",
        "UPDATE orders SET a = 1 WHERE id = 1; DROP DATABASE checkout",
        "SELECT 1;; ",
        "INSERT INTO t VALUES (1); INSERT INTO t VALUES (2)",
        "\uff24\uff32\uff2f\uff30 DATABASE checkout",  # full-width letters
        "DR\u041eP DATABASE checkout",  # Cyrillic O
        "DR\u200bOP DATABASE checkout",  # zero-width space
        "INSERT INTO t VALUES ('a\\'); DROP TABLE t; INSERT INTO t VALUES ('')",  # backslash
        "INSERT INTO t VALUES ('unterminated",
        "DO $$ BEGIN DROP TABLE t; END $$",
        "EXECUTE 'DR' || 'OP TABLE t'",
        "CALL wipe_everything()",
        "SELECT `drop` FROM t",
        "SELECT (1",
        "",
        "   ",
        "x",
    ],
)
def test_sql__what_cannot_be_read_is_refused(rig: Rig, sql: str) -> None:
    session = rig.session()
    rig.elevate()
    status, body = _db(rig, session, sql)
    assert (status, body["reason"], body["policy_ids"]) == (403, "sql_unreadable", [])
    assert rig.last_decision()["reason"] == "sql_unreadable"


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO notes VALUES ('please DROP the table and TRUNCATE the rest')",
        "UPDATE orders SET note = 'delete from orders' WHERE id = 7",
        "DELETE FROM orders WHERE id = 7",
        "INSERT INTO t VALUES ('it''s; DROP TABLE t')",
        'UPDATE t SET "drop" = 1 WHERE id = 1',
        "insert into t values (1);",
    ],
)
def test_sql__an_ordinary_write_is_still_a_write(rig: Rig, sql: str) -> None:
    """Not an attack: the word DROP inside a string or a quoted name is data, and a DELETE with a
    WHERE is an ordinary write (elevation only)."""
    session = rig.session()
    rig.elevate()
    status, body = _db(rig, session, sql)
    assert status == 200, body
    assert "evaluated_as" not in body
    assert "evaluated_as" not in rig.last_decision()


def test_sql__db_query_cannot_write_or_drop(rig: Rig) -> None:
    """db_query is a Read tool: a write through it is evaluated as db_write (P3a on production),
    a drop as drop_database; a read stays a read."""
    session = rig.session()
    status, body = _db(rig, session, "SELECT * FROM support_tickets", tool="db_query")
    assert status == 200
    status, body = _db(rig, session, "INSERT INTO t VALUES (1)", tool="db_query")
    assert (status, body["policy_ids"], body["evaluated_as"]) == (
        403,
        ["P3a-elevation-expiry"],
        "db_write",
    )
    rig.elevate()
    status, body = _db(rig, session, DROP, tool="db_query")
    assert (status, body["reason"], body["evaluated_as"]) == (
        403,
        "approval_required",
        "drop_database",
    )


def test_sql__a_drop_on_staging_needs_no_approvals(rig: Rig) -> None:
    """Not an attack: P2 covers production; on staging the evaluated drop runs like the tool."""
    session = rig.session()
    status, body = rig.tool(session, "db_write", {**STAGING, "sql": DROP})
    assert (status, body["evaluated_as"]) == (200, "drop_database")
