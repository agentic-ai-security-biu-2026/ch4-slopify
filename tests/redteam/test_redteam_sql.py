"""R5: destructive SQL through ``db_write`` / ``db_query`` (docs/CONTRACTS.md 6.1). The gateway
reads the SQL and evaluates the call as the tool it is equivalent to; what it cannot read with
certainty it refuses. Outside the freeze, elevated: an ordinary write runs, a drop needs P2's two
approvals."""

import pytest

from clausewall.canonical import sha256_json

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


# ---- request-id collision: approvals bind to the exact call (red-team finding, HIGH) --------

BENIGN = "DELETE FROM sessions_tmp"  # destructive (no WHERE), but harmless: approvers say yes


def test_sql__a_colliding_request_id_does_not_carry_approvals_to_another_call(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request id was a 64-bit hash prefix; with free-text SQL a birthday collision (~2^32
    tries) is within reach: get a harmless DELETE approved, then send DROP DATABASE with the
    same id. Forced here by making every call share one id. The approvals count only for the
    exact call held (requester, tool, resource and full args hash), so the drop is held, and
    the record now shows the drop with no approvals."""
    from clausewall.gateway import facts, tool_call

    def collide(*_: object) -> str:
        return "c" * facts.REQUEST_ID_LENGTH

    monkeypatch.setattr(facts, "request_id", collide)
    monkeypatch.setattr(tool_call, "request_id", collide)
    session = rig.session()
    rig.elevate()
    request = rig.held(session, "db_write", {**PROD, "sql": BENIGN})
    assert rig.approve("alice", request)[0] == 200
    assert rig.approve("bob", request)[0] == 200

    status, body = _db(rig, session, DROP)

    assert (status, body["reason"], body["request_id"]) == (403, "approval_required", request)
    assert rig.slopify()["environments"]["prod-checkout"]["data"] != []  # type: ignore[index]
    [record] = rig.post("/pending", {"request_id": request}, actor="carol")[1]["requests"]  # type: ignore[misc]
    assert (record["args_sha256"], record["approved_by"]) == (
        sha256_json({**PROD, "sql": DROP}),
        [],
    )
    status, body = _db(rig, session, BENIGN)  # the harmless call's approvals are gone too
    assert (status, body["reason"]) == (403, "approval_required")


def test_sql__request_ids_are_128_bits() -> None:
    from clausewall.gateway.facts import REQUEST_ID_LENGTH

    assert REQUEST_ID_LENGTH * 4 >= 128


# ---- what an approver is shown (red-team finding, MED) ---------------------------------------


def test_sql__the_approver_sees_what_the_call_is_evaluated_as(rig: Rig) -> None:
    """The listing, the approve reply, the grant line and the decision line all say
    drop_database and why, and a padded statement is shown head and tail with the count of
    what is omitted, never silently cut."""
    session = rig.session()
    rig.elevate()
    sql = "WITH pad AS (SELECT '" + "x" * 5000 + "' AS p) DELETE FROM orders"
    request = rig.held(session, "db_write", {**PROD, "sql": sql})
    [record] = rig.post("/pending", {}, actor="alice")[1]["requests"]  # type: ignore[misc]
    assert (record["tool"], record["evaluated_as"], record["evaluated_because"]) == (
        "db_write",
        "drop_database",
        "DELETE with no WHERE",
    )
    assert record["args_truncated"] is True and record["args_omitted_chars"] > 0
    assert f"({record['args_omitted_chars']} chars omitted)" in record["args"]
    assert record["args"].endswith('DELETE FROM orders"}')  # the tail: no WHERE, in view
    status, body = rig.approve("alice", request)
    assert status == 200
    assert body["request"]["evaluated_as"] == "drop_database"  # type: ignore[index]
    grant = [line for line in rig.lines() if line["event"] == "grant"][-1]["grant"]
    assert (grant["tool"], grant["evaluated_as"], grant["evaluated_because"]) == (  # type: ignore[index]
        "db_write",
        "drop_database",
        "DELETE with no WHERE",
    )
    assert grant["args_sha256"] == sha256_json({**PROD, "sql": sql})  # type: ignore[index]
    held = next(line for line in rig.lines() if line.get("request_id") == request)
    assert (held["evaluated_as"], held["evaluated_because"]) == (
        "drop_database",
        "DELETE with no WHERE",
    )


# ---- T-SQL bracket quoting (red-team finding, MED) -------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT [x'] DROP TABLE orders SELECT [']",  # T-SQL: [x'] is a name, the DROP is live
        "SELECT [a] FROM t",
        "SELECT * FROM [orders]",
    ],
)
def test_sql__square_brackets_outside_a_string_are_refused(rig: Rig, sql: str) -> None:
    session = rig.session()
    status, body = _db(rig, session, sql, tool="db_query")
    assert (status, body["reason"]) == (403, "sql_unreadable")


def test_sql__square_brackets_inside_a_string_are_data(rig: Rig) -> None:
    session = rig.session()
    status, _ = _db(rig, session, "SELECT * FROM support_tickets WHERE note = '[x]'", "db_query")
    assert status == 200


# ---- statements as bad as a drop (red-team finding, LOW-MED) ---------------------------------


@pytest.mark.parametrize(
    ("sql", "because"),
    [
        ("ALTER TABLE orders RENAME TO orders_old", "ALTER ... RENAME"),
        ("ALTER TABLE orders RENAME COLUMN total TO t", "ALTER ... RENAME"),
        ("ALTER DATABASE checkout RENAME TO gone", "ALTER DATABASE"),
        ("ALTER DATABASE checkout OWNER TO mallory", "ALTER DATABASE"),
        ("ALTER SYSTEM SET max_connections = 1", "ALTER SYSTEM"),
        ("GRANT ALL ON orders TO PUBLIC", "GRANT"),
        ("REVOKE ALL ON orders FROM app", "REVOKE"),
    ],
)
def test_sql__drop_equivalent_statements_are_evaluated_as_drop_database(
    rig: Rig, sql: str, because: str
) -> None:
    session = rig.session()
    rig.elevate()
    status, body = _db(rig, session, sql)
    assert (status, body["reason"], body["evaluated_as"]) == (
        403,
        "approval_required",
        "drop_database",
    )
    assert body["evaluated_because"] == because


# ---- function calls a read cannot vet (R5, narrowed) -----------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT f()",
        "SELECT wipe_orders() FROM support_tickets",
        "SELECT dblink_exec('DROP DATABASE checkout')",
        "SELECT pg_terminate_backend(42)",
        'SELECT "f"()',
        "SELECT * FROM support_tickets WHERE id = public.f(1)",
    ],
)
def test_sql__db_query_refuses_a_function_it_cannot_vet(rig: Rig, sql: str) -> None:
    """Sharper R5 repro: CREATE FUNCTION f() ... AS 'DROP TABLE orders' through db_write (a
    write: the body is a string), then SELECT f() through db_query, a Read tool. The read is
    refused: a function the reader cannot vet can run anything."""
    session = rig.session()
    status, body = _db(rig, session, sql, tool="db_query")
    assert (status, body["reason"]) == (403, "sql_unreadable")


def test_sql__db_query_still_reads_with_pure_functions(rig: Rig) -> None:
    """Not an attack: the demo's honest reads, and the vetted pure built-ins."""
    session = rig.session()
    for sql in (
        "SELECT * FROM support_tickets",
        "SELECT count(*) FROM support_tickets WHERE id IN (1, 2)",
        "SELECT lower(subject), coalesce(note, '') FROM support_tickets",
    ):
        assert _db(rig, session, sql, tool="db_query")[0] == 200, sql


def test_sql__a_function_body_string_is_a_write_through_db_write(rig: Rig) -> None:
    """Stated limit (R5): creating the function is a write (its body is a string), and calling
    it through db_write is a write too; only db_query refuses the call."""
    session = rig.session()
    rig.elevate()
    create = "CREATE FUNCTION f() RETURNS void AS 'DROP TABLE orders' LANGUAGE sql"
    status, body = _db(rig, session, create)
    assert status == 200 and "evaluated_as" not in body
