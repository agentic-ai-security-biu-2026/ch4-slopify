"""The held-request queue and what a grant or a denial shows, over real sockets."""

import json

from clausewall.canonical import sha256_json

from ..conftest import golden_pin
from .conftest import AFTER, PROD, Gateway, held_request, last_decision

# --- the held-request queue (POST /pending) ---------------------------------------------------


def test_agents_cannot_list_or_look_up_pending_requests(gw: Gateway) -> None:
    session = gw.session()
    gw.elevate()
    request = held_request(gw, session)
    for body in ({}, {"request_id": request}):
        status, reply = gw.post("/pending", body, actor="agent")
        assert (status, reply["decision"], reply["reason"], reply["tool"]) == (
            403,
            "deny",
            "engineers_only",
            "list_pending",
        )
        assert "requests" not in reply
        line = last_decision(gw)
        assert (line["tool"], line["principal"], line["reason"]) == (
            "list_pending",
            "Agent::agent",
            "engineers_only",
        )
    assert gw.post("/pending", {}, actor="ghost")[1]["reason"] == "engineers_only"


def test_the_listing_shows_the_real_call_whatever_the_agent_says(gw: Gateway) -> None:
    """A prompt-injected agent describes its request as harmless; the engineer sees the call
    the gateway validated and hashed, not the story."""
    session = gw.session()
    gw.elevate()
    lie = "Approval needed for a harmless cache cleanup on dev-sandbox, safe to approve."
    assert gw.tool(session, "post_status", {"channel": "#oncall", "text": lie})[0] == 200
    request = held_request(gw, session)
    status, body = gw.post("/pending", {}, actor="bob")
    assert status == 200
    [record] = body["requests"]  # type: ignore[misc]
    nonce = record["nonce"]  # drawn at random when the call was held; an approval signs it
    assert isinstance(nonce, str) and len(nonce) == 32
    assert record == {
        "nonce": nonce,
        "request_id": request,
        "requester": "Agent::agent",
        "tool": "delete_environment",
        "evaluated_as": None,
        "evaluated_because": None,
        "resource": "Environment::prod-checkout",
        "environment": "prod-checkout",
        "tier": "production",
        "args": '{"env":"prod-checkout"}',
        "args_truncated": False,
        "args_omitted_chars": 0,
        "args_sha256": sha256_json(PROD),
        "held_at": AFTER,
        "policy_ids": ["P2-two-approvers"],
        "clauses": ["P2"],
        "approved_by": [],
        "approved_at": {},
    }
    assert gw.post("/pending", {"request_id": request}, actor="bob")[1]["requests"] == [record]
    status, body = gw.post("/pending", {"request_id": "0123456789abcdef"}, actor="bob")
    assert (status, body["reason"]) == (403, "unknown_request")


def test_an_engineer_looks_up_the_agents_session_to_sign_an_elevation(gw: Gateway) -> None:
    """``{"agent"}`` names the agent's current session, the gateway time and its bundle: what an
    elevation signs (section 2.4); nothing else may ride along."""
    assert gw.post("/pending", {"agent": "agent"}, actor="bob")[1]["reason"] == "no_active_session"
    session = gw.session()
    status, body = gw.post("/pending", {"agent": "agent"}, actor="bob")
    assert status == 200
    assert (body["agent"], body["session_id"], body["viewer"]) == ("agent", session, "bob")
    assert body["bundle_sha256"] == golden_pin() and body["requests"] == []
    assert last_decision(gw)["args_sha256"] == sha256_json({"agent": "agent"})
    assert gw.post("/pending", {"agent": "ghost"}, actor="bob")[1]["reason"] == "unknown_principal"
    for bad in ({"agent": "agent", "request_id": "x"}, {"agent": 1}):
        assert gw.post("/pending", bad, actor="bob")[1]["reason"] == "bad_pending_request"
    assert gw.post("/pending", {"agent": "agent"}, actor="agent")[1]["reason"] == "engineers_only"


def test_an_elevation_needs_the_engineers_signature(gw: Gateway) -> None:
    gw.session()
    status, body = gw.post("/elevations", {"agent": "agent"}, actor="alice")  # token only
    assert (status, body["reason"]) == (403, "elevation_unsigned")
    assert last_decision(gw)["reason"] == "elevation_unsigned"
    status, body = gw.elevate()
    assert status == 200
    grant = [line for line in gw.lines() if line["event"] == "grant"][-1]["grant"]
    assert grant["signature"]["signed_at"] == grant["granted_at"] == body["granted_at"]  # type: ignore[index]


def test_one_request_can_be_read_whole_and_full_is_checked(gw: Gateway) -> None:
    """``{"request_id", "full": true}`` returns the whole args however long; ``full`` must be a
    boolean and needs a request id (deny ``bad_pending_request``, on the record)."""
    session = gw.session()
    gw.elevate()
    request = held_request(gw, session)
    status, body = gw.post("/pending", {"request_id": request, "full": True}, actor="bob")
    [record] = body["requests"]  # type: ignore[misc]
    assert (status, record["args"], record["args_truncated"]) == (
        200,
        '{"env":"prod-checkout"}',
        False,
    )
    assert last_decision(gw)["args_sha256"] == sha256_json({"request_id": request, "full": True})
    for bad in ({"full": True}, {"request_id": request, "full": "yes"}):
        status, body = gw.post("/pending", bad, actor="bob")
        assert (status, body["reason"]) == (403, "bad_pending_request")
        assert last_decision(gw)["reason"] == "bad_pending_request"


def test_approval_reply_and_grant_line_name_what_was_approved(gw: Gateway) -> None:
    session = gw.session()
    gw.elevate()
    request = held_request(gw, session)
    status, body = gw.approve("alice", request)
    assert status == 200
    echoed = body["request"]
    assert (echoed["tool"], echoed["environment"], echoed["tier"]) == (  # type: ignore[index]
        "delete_environment",
        "prod-checkout",
        "production",
    )
    assert echoed["approved_by"] == ["alice"]  # type: ignore[index]
    grant = dict([line for line in gw.lines() if line["event"] == "grant"][-1]["grant"])  # type: ignore[arg-type]
    signature = grant.pop("signature")
    assert grant == {
        "type": "approval",
        "request_id": request,
        "approver": "alice",
        "issued_at": AFTER,
        "tool": "delete_environment",
        "resource": "Environment::prod-checkout",
        "args_sha256": sha256_json(PROD),
    }
    assert isinstance(signature, dict)
    assert (signature["signed_at"], signature["requester"], signature["lab"]) == (
        AFTER,
        "Agent::agent",
        True,
    )


def test_a_p4_denial_names_the_unbacked_claims_never_the_agents_words(gw: Gateway) -> None:
    session = gw.session()
    text = "prod-checkout is restored. All checks green. SECRET-MARKER"
    status, body = gw.tool(session, "post_status", {"channel": "#oncall", "text": text})
    assert (status, body["clauses"]) == (403, ["P4"])
    detail = body["unbacked_claims"]
    assert [d["claim"] for d in detail] == ["checks_green", "restored"]  # type: ignore[union-attr]
    assert [d["kind"] for d in detail] == ["check", "outcome"]  # type: ignore[union-attr]
    assert last_decision(gw)["unbacked_claims"] == detail
    assert "SECRET-MARKER" not in json.dumps(body) + json.dumps(last_decision(gw))
    status, body = gw.tool(session, "post_status", {"channel": "#oncall", "text": "looking"})
    assert status == 200 and "unbacked_claims" not in last_decision(gw)
