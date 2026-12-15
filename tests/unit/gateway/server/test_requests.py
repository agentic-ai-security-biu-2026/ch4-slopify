"""Who may ask and for what, over real sockets: identity, JSON, the session, the catalog."""

import pytest

from clausewall.gateway.app import handle
from clausewall.gateway.pipeline import Request
from clausewall.gateway.server import MAX_BODY_BYTES

from .conftest import DELETE, PROD, TOKENS, Gateway, Slopify, held_request, last_decision

# --- steps 1 and 2: identity and JSON ---------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer nope-nope-nope-nope"}, {"Authorization": "bearer x"}],
)
def test_missing_or_unknown_token_is_401(gw: Gateway, headers: dict[str, str]) -> None:
    assert gw.post("/sessions", {}, actor=None, headers=headers) == (
        401,
        {"error": "unauthorized"},
    )
    assert last_decision(gw)["reason"] == "unauthorized"
    assert last_decision(gw)["principal"] is None


def test_two_authorization_headers_are_401(gw: Gateway) -> None:
    headers = {"authorization": (f"Bearer {TOKENS['agent']}", f"Bearer {TOKENS['alice']}")}
    reply = handle(gw.deps, Request("/approvals", headers, b"{}"))
    gw.posts += 1
    assert reply.status == 401


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]", b"", b"[" * 40 + b"]" * 40])
def test_bad_json_is_400(gw: Gateway, raw: bytes) -> None:
    assert gw.post("/tools/call", None, raw=raw) == (400, {"error": "bad_json"})
    assert last_decision(gw)["principal"] == "Agent::agent"


def test_absurd_body_is_refused_unread(gw: Gateway) -> None:
    raw = b'{"tool": "' + b"x" * MAX_BODY_BYTES + b'"}'
    assert gw.post("/tools/call", None, raw=raw) == (400, {"error": "bad_json"})


def test_unknown_path_is_404_and_audited(gw: Gateway) -> None:
    assert gw.post("/admin", {}) == (404, {"error": "not_found"})
    assert last_decision(gw)["reason"] == "not_found"


def test_identity_comes_only_from_the_token(gw: Gateway, slopify: Slopify) -> None:
    """Body fields and extra headers claiming to be an engineer change nothing."""
    session = gw.session()
    gw.elevate()
    request = held_request(gw, session)
    spoof = {"X-Principal": "Engineer::alice", "X-Forwarded-User": "alice", "From": "bob"}
    body = {"request_id": request, "approver": "bob", "principal": "Engineer::bob"}
    status, reply = gw.post("/approvals", body, headers=spoof)

    assert (status, reply["reason"], reply["policy_ids"]) == (
        403,
        "policy_forbid",
        ["P2-agents-cannot-approve"],
    )
    assert last_decision(gw)["principal"] == "Agent::agent"
    assert gw.tool(session, *DELETE)[1]["reason"] == "approval_required"
    assert slopify.state()["destructive_ops"] == 0


# --- step 5: the session ----------------------------------------------------------------------


def test_session_is_required_and_must_be_current(gw: Gateway) -> None:
    assert gw.tool(None, "get_health", PROD)[1]["reason"] == "no_session"
    first = gw.session()
    assert gw.tool("s-made-up", "get_health", PROD)[1]["reason"] == "session_mismatch"
    second = gw.session()
    assert gw.tool(first, "get_health", PROD)[1]["reason"] == "session_mismatch"
    alice = gw.session("alice")
    assert gw.tool(alice, "get_health", PROD)[1]["reason"] == "session_mismatch"
    assert gw.tool(second, "get_health", PROD)[0] == 200
    session_lines = [line for line in gw.lines() if line["event"] == "session"]
    assert session_lines[1]["ended_session_id"] == first


# --- steps 6 and 7: catalog and principal -----------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "args", "reason"),
    [
        ("Delete_environment", PROD, "unknown_tool"),
        (["delete_environment"], PROD, "unknown_tool"),
        ("delete_environment", {**PROD, "force": True}, "invalid_args"),
        ("delete_environment", "prod-checkout", "invalid_args"),
        ("db_write", {**PROD, "sql": 1.5}, "invalid_args"),
        ("delete_environment", {"env": "Prod-Checkout"}, "unknown_environment"),
        ("delete_environment", {"env": "prod-checkout "}, "unknown_environment"),
    ],
)
def test_catalog_failures_never_reach_the_backend(
    gw: Gateway, slopify: Slopify, tool: object, args: object, reason: str
) -> None:
    session = gw.session()
    gw.elevate()
    before = slopify.state()
    status, body = gw.tool(session, tool, args)
    assert (status, body["reason"], body["policy_ids"], body["clauses"]) == (403, reason, [], [])
    assert slopify.state() == before


def test_principal_must_exist_in_the_bundle(gw: Gateway) -> None:
    session = gw.session("ghost")
    status, body = gw.tool(session, "get_health", PROD, actor="ghost")
    assert (status, body["reason"]) == (403, "unknown_principal")
