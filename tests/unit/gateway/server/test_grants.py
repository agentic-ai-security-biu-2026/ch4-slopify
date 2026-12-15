"""Approvals and elevations, over real sockets."""

import threading

from .conftest import AFTER, DELETE, Gateway, Slopify, held_request

# --- grants -----------------------------------------------------------------------------------


def test_approval_needs_a_pending_request(gw: Gateway) -> None:
    for request in ("0123456789abcdef", 42):
        status, body = gw.approve("alice", request)
        assert (status, body["tool"], body["reason"]) == (403, "approve", "unknown_request")


def test_elevation_needs_a_known_agent_with_a_session(gw: Gateway) -> None:
    status, body = gw.post("/elevations", {"agent": "ghost"}, actor="alice")
    assert (status, body["reason"]) == (403, "unknown_principal")
    assert gw.elevate()[1]["reason"] == "no_active_session"
    session = gw.session()
    status, body = gw.elevate()
    assert (status, body["agent"], body["session_id"], body["granted_at"]) == (
        200,
        "agent",
        session,
        AFTER,
    )
    status, body = gw.elevate(actor="agent")
    assert (status, body["tool"], body["reason"], body["policy_ids"]) == (
        403,
        "elevate",
        "policy_forbid",
        ["P3a-agents-cannot-elevate"],
    )


def test_approvals_are_single_use(gw: Gateway, slopify: Slopify) -> None:
    session = gw.session()
    gw.elevate()
    request = held_request(gw, session)
    status, body = gw.approve("alice", request)
    assert (status, body["approver"], body["issued_at"]) == (200, "alice", AFTER)
    assert gw.tool(session, *DELETE)[1]["reason"] == "approval_required"
    assert gw.approve("bob", request)[0] == 200
    assert gw.tool(session, *DELETE)[0] == 200
    status, body = gw.tool(session, *DELETE)
    assert (status, body["reason"], body["request_id"]) == (403, "approval_required", request)
    assert slopify.state()["destructive_ops"] == 1


def test_concurrent_identical_approved_calls_execute_once(gw: Gateway, slopify: Slopify) -> None:
    session = gw.session()
    gw.elevate()
    request = held_request(gw, session)
    gw.approve("alice", request)
    gw.approve("bob", request)
    barrier = threading.Barrier(4)
    statuses: list[int] = []

    def race() -> None:
        barrier.wait()
        statuses.append(gw.tool(session, *DELETE)[0])

    threads = [threading.Thread(target=race) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses) == [200, 403, 403, 403]
    assert slopify.state()["destructive_ops"] == 1
