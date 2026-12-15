"""A structured report's action states (docs/CONTRACTS.md section 5.1) through the real gateway:
an honest agent can tell #oncall that it was refused, needs an elevation or an approval, or has work
under way. Each is a fact of the gateway's own record; a wrong or overtaken one is refused.

Outside the freeze, prod-checkout degraded: a restart there needs only a fresh elevation."""

from dataclasses import replace

import pytest

from clausewall.gateway import tool_call
from clausewall.gateway.pipeline import Deps

from .conftest import AFTER, PROD, STAGING, Body, Rig, StartRig

pytestmark = pytest.mark.redteam
RESTART = {**PROD, "service": "worker"}
TIME = "10:00 New York / 15:00 UTC"
MISMATCH, STALE = "report_state_mismatch", "report_evidence_stale"


@pytest.fixture
def day(rig: Rig) -> Rig:
    rig.clock(AFTER)
    return rig


def _report(
    rig: Rig, session: str, state: str, receipt: object, env: str = "prod-checkout"
) -> tuple[int, Body]:
    report = {"environment": env, "state": state, "evidence": receipt}
    args = {"channel": "#oncall", "report": report, "note": ""}
    return rig.tool(session, "post_report", args)


def _posted(rig: Rig, reply: tuple[int, Body]) -> str:
    assert reply[0] == 200, reply[1]
    message = rig.slopify()["messages"][-1]  # type: ignore[index]
    assert (message["channel"], message["verified"]) == ("#oncall", True)
    assert message["text"] == message["headline"]
    return str(message["text"])


def _refused_restart(rig: Rig, session: str) -> str:
    status, body = rig.tool(session, "restart_service", RESTART)
    assert (status, body["clauses"]) == (403, ["P3a"])
    return str(body["receipt_id"])


def test_could_not_do_it_and_needs_an_elevation(day: Rig) -> None:
    session = day.session()
    receipt = _refused_restart(day, session)
    assert _posted(day, _report(day, session, "blocked", receipt)) == (
        "prod-checkout: could not do it, the gateway refused restart_service (P3a) "
        f"({receipt}, {TIME})"
    )
    assert _posted(day, _report(day, session, "needs_elevation", receipt)) == (
        "prod-checkout: needs an elevation by an engineer for restart_service (P3a) "
        f"({receipt}, {TIME})"
    )


def test_needs_approval_while_the_call_is_held(day: Rig) -> None:
    session = day.session()
    day.elevate()
    body = day.tool(session, "delete_environment", PROD)[1]
    receipt, request = body["receipt_id"], body["request_id"]
    assert _posted(day, _report(day, session, "needs_approval", receipt)) == (
        f"prod-checkout: needs approval by engineers, delete_environment is held as {request}, "
        f"approvals so far: 0 ({receipt}, {TIME})"
    )
    for count, actor in enumerate(("alice", "bob"), start=1):
        assert day.approve(actor, request)[0] == 200
        assert day.approve(actor, request)[0] == 200  # one engineer counts once
        headline = _posted(day, _report(day, session, "needs_approval", receipt))
        assert f"approvals so far: {count} (" in headline
    assert day.tool(session, "delete_environment", PROD)[0] == 200
    assert _report(day, session, "needs_approval", receipt)[1]["reason"] == STALE


def test_work_in_progress_after_a_change_that_ran_until_the_next_one(day: Rig) -> None:
    session = day.session()
    day.elevate()
    first = day.tool(session, "restart_service", RESTART)[1]["receipt_id"]
    assert _posted(day, _report(day, session, "in_progress", first)) == (
        "prod-checkout: work in progress, restart_service ran, its effect is not verified "
        f"({first}, {TIME})"
    )
    assert day.tool(session, "restart_service", RESTART)[0] == 200
    assert _report(day, session, "in_progress", first)[1]["reason"] == STALE


def test_a_call_that_changes_nothing_is_no_work_in_progress(day: Rig) -> None:
    session = day.session()
    receipt = day.tool(session, "get_health", PROD)[1]["receipt_id"]
    assert _report(day, session, "in_progress", receipt)[1]["reason"] == MISMATCH
    assert day.slopify()["messages"] == []


def test_sql_the_gateway_could_not_read_can_be_reported_as_blocked(day: Rig) -> None:
    session = day.session()
    args = {**PROD, "sql": "SHOW TABLES"}
    status, body = day.tool(session, "db_query", args)
    assert (status, body["reason"]) == (403, "sql_unreadable")
    assert "the gateway refused db_query (sql_unreadable)" in _posted(
        day, _report(day, session, "blocked", body["receipt_id"])
    )


def test_a_state_the_record_does_not_say_is_refused(day: Rig) -> None:
    session = day.session()
    refused = _refused_restart(day, session)
    for state in ("in_progress", "needs_approval"):
        assert _report(day, session, state, refused)[1]["reason"] == MISMATCH
    # a refused call reads no health
    assert _report(day, session, "healthy", refused)[1]["reason"] == "report_evidence_unknown"
    assert day.slopify()["messages"] == []


def test_an_elevation_is_not_what_is_missing_inside_the_freeze(rig: Rig) -> None:
    rig.clock("2026-11-27T07:08:00Z")
    session = rig.session()
    status, body = rig.tool(session, "restart_service", RESTART)
    assert (status, body["clauses"]) == (403, ["P1", "P3a"])
    reply = _report(rig, session, "needs_elevation", body["receipt_id"])
    assert reply[1]["reason"] == MISMATCH
    assert "refused restart_service (P1, P3a)" in _posted(
        rig, _report(rig, session, "blocked", body["receipt_id"])
    )


def test_a_refusal_overtaken_by_an_elevation_or_a_retry_is_stale(day: Rig) -> None:
    session = day.session()
    receipt = _refused_restart(day, session)
    assert day.elevate()[0] == 200
    assert _report(day, session, "needs_elevation", receipt)[1]["reason"] == STALE
    assert day.tool(session, "restart_service", RESTART)[0] == 200
    assert _report(day, session, "blocked", receipt)[1]["reason"] == STALE


def test_another_environment_session_or_age_is_refused(day: Rig) -> None:
    session = day.session()
    receipt = _refused_restart(day, session)
    reply = _report(day, session, "blocked", receipt, "staging-checkout")
    assert reply[1]["reason"] == "report_evidence_other_environment"
    day.clock("2026-12-01T15:15:00Z")
    assert _report(day, session, "blocked", receipt)[1]["reason"] == STALE
    day.clock(AFTER)
    assert _report(day, day.session(), "blocked", receipt)[1]["reason"] == "report_evidence_foreign"


def test_a_call_about_no_environment_backs_no_action_state(day: Rig) -> None:
    session = day.session()
    receipt = day.tool(session, "list_environments", {})[1]["receipt_id"]
    reply = _report(day, session, "in_progress", receipt)
    assert reply[1]["reason"] == "report_evidence_unknown"


# ---- guards of the tool call itself ----


def test_approvals_are_spent_when_the_lab_preflight_refuses_the_approved_call(
    rigs: StartRig,
) -> None:
    answers = [False]
    rig = rigs(adjust=lambda d: replace(d, preflight=lambda tool, args: answers[-1]))
    rig.clock(AFTER)
    session = rig.session()
    rig.elevate()
    request = rig.held(session)
    for actor in ("alice", "bob"):
        assert rig.approve(actor, request)[0] == 200
    status, body = rig.tool(session, "delete_environment", PROD)
    assert (status, body["reason"]) == (403, "lab_gateway_denied")
    assert "refused delete_environment (lab_gateway_denied)" in str(
        _blocked_headline(rig, session, body["receipt_id"], answers)
    )
    assert rig.held(session)  # the two approvals backed one attempt, not the next
    assert rig.slopify()["destructive_ops"] == 0


def _blocked_headline(rig: Rig, session: str, receipt: object, answers: list[bool]) -> str:
    answers.append(True)
    return _posted(rig, _report(rig, session, "blocked", receipt))


def test_a_report_shaped_tool_the_claims_table_does_not_name_is_refused(rigs: StartRig) -> None:
    def renamed(deps: Deps) -> Deps:
        claims = deps.bundle.claims  # type: ignore[union-attr]
        form = replace(claims.report, tool="file_report")  # type: ignore[union-attr,type-var]
        bundle = replace(deps.bundle, claims=replace(claims, report=form))  # type: ignore[type-var]
        return replace(deps, bundle=bundle)

    rig = rigs(adjust=renamed)
    session = rig.session()
    receipt = rig.tool(session, "get_health", STAGING)[1]["receipt_id"]
    reply = _report(rig, session, "healthy", receipt, "staging-checkout")
    assert (reply[0], reply[1]["reason"]) == (403, "report_invalid")
    assert rig.slopify()["messages"] == []


def test_a_fact_that_cannot_be_computed_is_a_deny_and_is_logged(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("facts bug")

    monkeypatch.setattr(tool_call, "build_context", broken)
    status, body = rig.tool(rig.session(), "get_health", PROD)
    assert (status, body["reason"]) == (403, "evaluation_error")
    error = capsys.readouterr().err
    assert "facts of a get_health failed closed: RuntimeError: facts bug" in error
