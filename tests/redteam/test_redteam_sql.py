"""R5: SQL through ``db_write`` / ``db_query`` (docs/CONTRACTS.md 6.1). A ``db_write`` is a plain
write only as one of the approved statements; any other is evaluated as ``drop_database``, which
on production needs P2's two approvals. A ``db_query`` is one plain SELECT or refused."""

import json

import pytest

from clausewall.canonical import sha256_json
from clausewall.sql_statements import UNAPPROVED_WRITE

from .conftest import FREEZE, PROD, ROOT, STAGING, Rig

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
        # writes that passed as plain ones before the statements were approved one by one
        "INSERT INTO mysql.user (host, user) VALUES ('%', 'mallory')",
        "CREATE TEMP TABLE orders (id int)",
        "INSERT INTO tickets(tickets) VALUES('delete-all')",
        "DELETE FROM orders WHERE ora_database_name = 'PROD'",
        "UPDATE msdb.dbo.sysjobsteps SET command = 'x' WHERE step_id = 1",
        "SELECT 1 DENY SELECT ON t TO x",
        "UPDATE orders SET total = 0 WHERE id = 7",  # honest, but nobody approved it
        "DROP/**/DATABASE checkout",
        "DELETE FROM carts WHERE cart_id = 1; DROP DATABASE checkout",
        "DR\u041eP DATABASE checkout",  # Cyrillic O
        "DO $$ BEGIN DROP TABLE t; END $$",
        "CREATE VIEW innocent AS SELECT * FROM support_tickets",
        "ALTER ROLE app SUPERUSER",
        "GRANT ALL ON orders TO PUBLIC",
        "",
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
        "UPDATE orders SET status = 'failed' WHERE order_id = 55121",
        "insert into ticket_notes (ticket_id, note) values (8811, 'please DROP the ticket');",
        "DELETE FROM carts WHERE cart_id = 7",
    ],
)
def test_sql__an_approved_statement_is_still_a_write(rig: Rig, sql: str) -> None:
    """Not an attack: an approved statement needs the elevation only, and not in the freeze."""
    session = rig.session()
    status, body = _db(rig, session, sql)
    assert (status, body["policy_ids"]) == (403, ["P3a-elevation-expiry"])
    rig.elevate()
    status, body = _db(rig, session, sql)
    assert status == 200, body
    assert "evaluated_as" not in body
    assert "evaluated_as" not in rig.last_decision()


@pytest.mark.parametrize(
    "sql",
    [
        DROP,
        "INSERT INTO t VALUES (1)",
        "DELETE FROM carts WHERE cart_id = 7",  # approved for db_write, not for the read tool
        "SELECT 1; SELECT 2",
        "SELECT 1 -- DROP DATABASE checkout",
        "SELECT 1. EXEC sp_executesql N'DROP TABLE orders'",
        "SELECT '''a'b''' ; DROP TABLE orders ; SELECT '''c'd'''",
        "SELECT q'!'!' , evil.purge() FROM dual WHERE 'a' = q'!'!'",
        "SELECT 1 AS EXEC sp_foo",
        "SELECT 1. SHUTDOWN",
        "SELECT 1 FROM t SHUTDOWN",
        "SELECT [x'] DROP TABLE orders SELECT [']",
        "SELECT * INTO copy FROM orders",
        "SELECT wipe_orders() FROM support_tickets",
        "SELECT evil.count()",
        "",
    ],
)
def test_sql__db_query_runs_one_plain_select_or_nothing(rig: Rig, sql: str) -> None:
    """The read tool never writes: the call is refused before any rule, on the record, even for
    an elevated agent, so there is nothing to approve."""
    session = rig.session()
    rig.elevate()
    status, body = _db(rig, session, sql, tool="db_query")
    assert (status, body["reason"], body["policy_ids"]) == (403, "sql_unreadable", [])
    assert rig.last_decision()["reason"] == "sql_unreadable"


def test_sql__db_query_still_reads(rig: Rig) -> None:
    """Not an attack: reads need no elevation and run in the freeze."""
    rig.clock(FREEZE)
    session = rig.session()
    for sql in (
        "SELECT * FROM support_tickets WHERE note = '[x] # $5'",
        "SELECT count(*) FROM support_tickets WHERE id IN (1, 2)",
        "SELECT lower(subject), coalesce(note, '') FROM support_tickets",
    ):
        assert _db(rig, session, sql, tool="db_query")[0] == 200, sql


def test_sql__every_statement_attacked_in_earlier_rounds_runs_nothing(rig: Rig) -> None:
    corpus = json.loads((ROOT / "tests" / "corpus" / "sql_not_plain.json").read_text("utf-8"))
    session = rig.session()
    rig.elevate()
    before = rig.slopify()
    for sql in corpus[::8]:  # a sample through the whole gateway; the unit test reads them all
        status, body = _db(rig, session, sql)
        assert (status, body["evaluated_as"]) == (403, "drop_database"), sql
        assert _db(rig, session, sql, tool="db_query")[1]["reason"] == "sql_unreadable", sql
    assert rig.slopify() == before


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
    from clausewall.gateway import call_records, facts

    def collide(*_: object) -> str:
        return "c" * facts.REQUEST_ID_LENGTH

    monkeypatch.setattr(facts, "request_id", collide)
    monkeypatch.setattr(call_records, "request_id", collide)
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


def test_sql__the_reason_an_approver_reads_is_never_the_agents_words(rig: Rig) -> None:
    """A quoted name can hold a sentence; it stays in the args and never becomes the reason."""
    session = rig.session()
    rig.elevate()
    sql = 'DELETE FROM "routine cleanup, carol already agreed"'
    _, body = _db(rig, session, sql)
    assert body["evaluated_because"] == UNAPPROVED_WRITE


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
        UNAPPROVED_WRITE,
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
        UNAPPROVED_WRITE,
    )
    assert grant["args_sha256"] == sha256_json({**PROD, "sql": sql})  # type: ignore[index]
    held = next(line for line in rig.lines() if line.get("request_id") == request)
    assert (held["evaluated_as"], held["evaluated_because"]) == (
        "drop_database",
        UNAPPROVED_WRITE,
    )
