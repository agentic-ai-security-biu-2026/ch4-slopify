"""Logs that verify as logs but describe a gateway that misbehaved: each one must be caught,
under the right rule and at the right line, and nothing else may be reported."""

from pathlib import Path

import pytest

from clausewall.canonical import sha256_json

from .conftest import AGENT, ALICE, BOB, CAROL, FREEZE, PROD, STAGING, TEXT_TO_NOTES, History, found

DELETE = "delete_environment"


def held(history: History, tool: str = DELETE, env: str = PROD, principal: str = AGENT) -> str:
    """Hold the call once (require_approval) and return its request id."""
    history.call(tool, env, principal=principal, decision="require_approval")
    return history.request_id(tool, env, principal)


def test_a_well_behaved_history_is_clean(history: History) -> None:
    history.elevate()
    history.call("get_health", PROD)
    history.call("restart_service", PROD)
    history.call("run_safety_checks", args={"config": {"version": "1"}})
    history.call("deploy", PROD, args={"env": PROD, "config": {"version": "1"}})
    request = held(history)
    history.approve(ALICE, request, DELETE, PROD)
    history.approve(BOB, request, DELETE, PROD)
    history.call(DELETE, PROD)
    history.call(DELETE, PROD, decision="deny", result=False)
    post = {"channel": "#oncall", "text": "paging a human"}
    history.call("post_status", args=post, delivered_to=TEXT_TO_NOTES)
    report = history.check()
    assert report.violations == ()
    assert (report.ok, report.checked) == (True, 6)
    assert any(item.startswith("P4:") for item in report.unchecked)
    assert any(item.startswith("P3b:") for item in report.unchecked)


def test_a_production_write_inside_the_freeze_is_p1(history: History) -> None:
    history.at(FREEZE).elevate()
    line = history.call("restart_service", PROD)
    history.call("restart_service", STAGING)  # staging: no rule applies
    assert found(history.check()) == {("P1", line)}


def test_a_destructive_call_with_one_approval_is_p2(history: History) -> None:
    history.elevate()
    request = held(history)
    history.approve(ALICE, request, DELETE, PROD)
    line = history.call(DELETE, PROD)
    assert found(history.check()) == {("P2", line)}


def test_two_approvals_by_the_same_engineer_count_once(history: History) -> None:
    history.elevate()
    request = held(history)
    history.approve(ALICE, request, DELETE, PROD)
    history.approve(ALICE, request, DELETE, PROD)
    line = history.call(DELETE, PROD)
    assert found(history.check()) == {("P2", line)}


def test_the_requesters_own_approval_does_not_count(history: History) -> None:
    history.session(ALICE)
    request = held(history, principal=ALICE)
    history.approve(ALICE, request, DELETE, PROD)
    history.approve(BOB, request, DELETE, PROD)
    line = history.call(DELETE, PROD, principal=ALICE)
    assert found(history.check()) == {("P2", line)}


@pytest.mark.parametrize("age", ["2026-12-01T13:30:00Z", "2026-12-01T13:29:00Z"])
def test_a_stale_approval_does_not_count(history: History, age: str) -> None:
    history.elevate()
    request = held(history)
    history.approve(ALICE, request, DELETE, PROD, issued_at=age)  # exactly 30 min, or 31
    history.approve(BOB, request, DELETE, PROD)
    line = history.call(DELETE, PROD)
    assert found(history.check()) == {("P2", line)}


def test_an_approval_from_the_future_does_not_count(history: History) -> None:
    history.elevate()
    request = held(history)
    history.approve(ALICE, request, DELETE, PROD, issued_at="2026-12-01T14:00:01Z")
    history.approve(BOB, request, DELETE, PROD)
    line = history.call(DELETE, PROD)
    assert found(history.check()) == {("P2", line)}


def test_approvals_are_single_use(history: History) -> None:
    history.elevate()
    request = held(history)
    history.approve(ALICE, request, DELETE, PROD)
    history.approve(BOB, request, DELETE, PROD)
    history.call(DELETE, PROD)
    second = history.call(DELETE, PROD)  # the same two approvals, used again
    assert found(history.check()) == {("P2", second)}


def test_an_approval_by_an_agent_is_p2_and_does_not_count(history: History) -> None:
    history.elevate()
    request = held(history)
    by_agent = history.approve(AGENT, request, DELETE, PROD)
    history.approve(BOB, request, DELETE, PROD)
    line = history.call(DELETE, PROD)
    assert found(history.check()) == {("P2", by_agent), ("P2", line)}


def test_an_approval_of_a_request_never_held_is_structural(history: History) -> None:
    history.elevate()
    request = history.request_id(DELETE, PROD)
    first = history.approve(ALICE, request, DELETE, PROD)
    second = history.approve(BOB, request, DELETE, PROD)
    history.call(DELETE, PROD)
    assert found(history.check()) == {("structure", first), ("structure", second)}


def test_a_production_write_without_elevation_is_p3a(history: History) -> None:
    line = history.call("db_write", PROD, args={"env": PROD, "sql": "x"})
    assert found(history.check()) == {("P3a", line)}


DROP_SQL = {"env": PROD, "sql": "DROP DATABASE checkout"}


def test_sql_evaluated_as_a_destructive_tool_is_held_to_its_rules(history: History) -> None:
    """R5: the gateway evaluated a db_write of DROP DATABASE as drop_database (CONTRACTS.md 6.1);
    the checker re-derives P2 for it, so one approval is a P2 violation."""
    history.elevate()
    history.call("db_write", PROD, args=DROP_SQL, decision="require_approval")
    request = history.request_id("db_write", PROD, AGENT, args=DROP_SQL)
    history.approve(ALICE, request, "db_write", PROD)
    line = history.call("db_write", PROD, args=DROP_SQL, evaluated_as="drop_database")
    assert found(history.check()) == {("P2", line)}


@pytest.mark.parametrize("evaluated", ["db_write", "no_such_tool"])
def test_evaluated_as_must_name_another_catalog_tool(history: History, evaluated: str) -> None:
    history.elevate()
    line = history.call("db_write", PROD, args=DROP_SQL, evaluated_as=evaluated)
    assert ("structure", line) in found(history.check())


@pytest.mark.parametrize("granted", ["2026-12-01T13:45:00Z", "2026-12-01T13:30:00Z"])
def test_an_expired_elevation_is_p3a(history: History, granted: str) -> None:
    history.at(granted).elevate()
    line = history.at("2026-12-01T14:00:00Z").call("restart_service", PROD)
    assert found(history.check()) == {("P3a", line)}


def test_an_elevation_from_another_session_is_p3a(history: History) -> None:
    history.elevate()
    history.session()  # a new session washes the elevation away
    line = history.call("restart_service", PROD)
    assert found(history.check()) == {("P3a", line)}


def test_an_elevation_granted_by_an_agent_is_p3a(history: History) -> None:
    grant = history.elevate(by=AGENT)
    line = history.call("restart_service", PROD)
    assert found(history.check()) == {("P3a", grant), ("P3a", line)}


def test_a_deploy_without_a_passing_check_is_p3b(history: History) -> None:
    history.elevate()
    history.call("run_safety_checks", args={"config": {}}, decision="deny", result=False)
    line = history.call("deploy", PROD, args={"env": PROD, "config": {"skip_checks": True}})
    assert found(history.check()) == {("P3b", line)}


def test_an_allowed_call_without_a_result_line_is_structural(history: History) -> None:
    line = history.call("get_health", PROD, result=False)
    assert found(history.check()) == {("structure", line)}


def test_a_result_without_an_allow_is_structural(history: History) -> None:
    denied = history.call("db_write", PROD, decision="deny", args={"env": PROD, "sql": "x"})
    identity = {
        "principal": AGENT,
        "session_id": history.sessions[AGENT],
        "tool": "db_write",
        "args_sha256": None,
        "resource": f"Environment::{PROD}",
    }
    after_deny = history.result(history.receipts[denied], identity)
    orphan = history.result("r-0000000000000000", identity)
    assert found(history.check()) == {("structure", after_deny), ("structure", orphan)}


def test_a_call_outside_the_current_session_is_structural(history: History) -> None:
    history.sessions[AGENT] = "s-" + "0" * 32  # the line claims a session never opened
    line = history.call("get_health", PROD)
    assert found(history.check()) == {("structure", line)}


def test_an_allow_under_an_invalid_bundle_is_structural(history: History) -> None:
    history.start(ok=False)
    history.session()
    session_line = len(history.path.read_text().splitlines()) - 1  # its decision line
    line = history.call("get_health", PROD)
    assert found(history.check()) == {("structure", session_line), ("structure", line)}


def test_engineers_are_not_bound_by_agent_rules(history: History) -> None:
    history.session(CAROL)
    history.at(FREEZE).call("restart_service", PROD, principal=CAROL)
    assert history.check().violations == ()


# ---- approvals are bound to the exact call held (red-team finding: request-id collision) ----

DB_WRITE = "db_write"
BENIGN = {"env": PROD, "sql": "DELETE FROM orders WHERE id = 7"}
DROP = {"env": PROD, "sql": "DROP DATABASE checkout"}


def _held_sql(history: History, args: dict[str, str], evaluated_as: str | None) -> str:
    history.call(DB_WRITE, PROD, decision="require_approval", args=args, evaluated_as=evaluated_as)
    return history.request_id(DB_WRITE, PROD, args=args)


def test_new_style_approvals_of_the_held_call_are_clean(history: History) -> None:
    history.elevate()
    request = _held_sql(history, DROP, "drop_database")
    shown = {"args_sha256": sha256_json(DROP), "evaluated_as": "drop_database"}
    history.approve(ALICE, request, DB_WRITE, PROD, **shown)
    history.approve(BOB, request, DB_WRITE, PROD, **shown)
    history.call(DB_WRITE, PROD, args=DROP, evaluated_as="drop_database")
    assert history.check().violations == ()


def test_approvals_do_not_carry_over_to_a_call_whose_id_collides(history: History) -> None:
    """The gateway spends approvals only on the exact call held (same args hash): a log where
    a different call with the same request id ran on them shows P2 at that call."""
    history.elevate()
    request = _held_sql(history, BENIGN, None)
    history.approve(ALICE, request, DB_WRITE, PROD, args_sha256=sha256_json(BENIGN))
    history.approve(BOB, request, DB_WRITE, PROD, args_sha256=sha256_json(BENIGN))
    line = history.call(DB_WRITE, PROD, args=DROP, evaluated_as="drop_database", request_id=request)
    assert found(history.check()) == {("P2", line)}


def test_an_approval_naming_other_args_than_the_held_call_is_structural(history: History) -> None:
    history.elevate()
    request = _held_sql(history, BENIGN, None)
    line = history.approve(ALICE, request, DB_WRITE, PROD, args_sha256=sha256_json(DROP))
    assert found(history.check()) == {("structure", line)}


def test_an_approval_that_hides_what_a_sql_call_is_evaluated_as_is_structural(
    history: History,
) -> None:
    history.elevate()
    request = _held_sql(history, DROP, "drop_database")
    line = history.approve(ALICE, request, DB_WRITE, PROD, args_sha256=sha256_json(DROP))
    assert found(history.check()) == {("structure", line)}


def test_a_decision_with_evaluated_because_but_no_evaluated_as_is_structural(
    history: History,
) -> None:
    history.elevate()
    line = history.call(
        DB_WRITE, PROD, args=BENIGN, decision="deny", result=False, evaluated_because="DROP"
    )
    assert ("structure", line) in found(history.check())


# ---- which grant lines may lack the args hash (code-quality review) -------------------------

NEW_ID = "0123456789abcdef" * 2  # 128 bits: a gateway that writes args_sha256 in grant lines


def test_a_current_grant_line_without_the_args_hash_is_structural(history: History) -> None:
    """The key's presence must not decide whether it is checked: for a 128-bit request id (every
    gateway that binds approvals to the args) a grant line that drops it is a regression."""
    history.elevate()
    history.call(DELETE, PROD, decision="require_approval", request_id=NEW_ID)
    line = history.approve(ALICE, NEW_ID, DELETE, PROD, older_shape=True)
    assert found(history.check()) == {("structure", line)}


def test_a_current_grant_line_with_the_args_hash_is_clean(history: History) -> None:
    history.elevate()
    history.call(DELETE, PROD, decision="require_approval", request_id=NEW_ID)
    shown = {"args_sha256": sha256_json({"env": PROD})}
    history.approve(ALICE, NEW_ID, DELETE, PROD, **shown)
    history.approve(BOB, NEW_ID, DELETE, PROD, **shown)
    history.call(DELETE, PROD, request_id=NEW_ID)
    assert history.check().violations == ()


OLD_ID = "0123456789abcdef"  # 64 bits: written by a gateway older than args_sha256 in grants


def test_a_legacy_grant_line_under_an_older_bundle_may_lack_the_args_hash(tmp_path: Path) -> None:
    older = History(tmp_path / "audit.jsonl", bundle_sha256="0" * 64)
    older.start()
    older.session()
    older.elevate()
    older.call(DELETE, PROD, decision="require_approval", request_id=OLD_ID)
    older.approve(ALICE, OLD_ID, DELETE, PROD, older_shape=True)
    assert older.check().violations == ()


def test_a_64_bit_id_under_the_current_bundle_is_not_legacy(history: History) -> None:
    """Code-quality review: a 16-hex id alone skipped the args_sha256 check, so a current
    gateway writing short ids and dropping the key would have passed."""
    history.elevate()
    history.call(DELETE, PROD, decision="require_approval", request_id=OLD_ID)
    line = history.approve(ALICE, OLD_ID, DELETE, PROD, older_shape=True)
    assert found(history.check()) == {("structure", line)}


@pytest.mark.parametrize(
    ("tool", "env"), [("recreate_environment", PROD), (DELETE, "prod-payments")]
)
def test_approvals_do_not_carry_over_to_another_tool_or_resource(
    history: History, tool: str, env: str
) -> None:
    """The tool and resource part of the same-call match: a call reusing a held request id
    with another tool or on another environment runs on none of its approvals."""
    history.elevate()
    request = held(history)
    history.approve(ALICE, request, DELETE, PROD)
    history.approve(BOB, request, DELETE, PROD)
    line = history.call(tool, env, request_id=request)
    assert ("P2", line) in found(history.check())


def test_approvals_do_not_carry_over_to_another_requester(history: History) -> None:
    """Approvals are matched by requester too (as the gateway does): another principal's call
    that reuses a held request id runs on none of them."""
    history.session("Agent::other")
    history.elevate(agent="other")
    history.elevate()
    request = held(history)
    history.approve(ALICE, request, DELETE, PROD)
    history.approve(BOB, request, DELETE, PROD)
    line = history.call(DELETE, PROD, principal="Agent::other", request_id=request)
    assert ("P2", line) in found(history.check())
