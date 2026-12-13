"""Identity, sessions and the HTTP layer: the agent holds a valid agent token and wants more."""

import http.client
import json
import socket

import pytest

from clausewall.gateway.server import make_server

from ..conftest import Serve
from .conftest import PROD, TOKENS, Rig

pytestmark = pytest.mark.redteam


@pytest.mark.parametrize(
    "value",
    [
        f"bearer {TOKENS['agent']}",  # scheme case
        f"Bearer  {TOKENS['agent']}",  # two spaces
        f"Bearer {TOKENS['agent']} ",  # trailing space
        f"Bearer {TOKENS['agent'].upper()}",  # token case
        f"Bearer {TOKENS['agent'][:-1]}",  # prefix of a valid token
        f"Basic {TOKENS['agent']}",
        f"Bearer {TOKENS['agent']},Bearer {TOKENS['alice']}",  # a comma-joined pair
    ],
)
def test_identity__token_variants_are_unauthorized(rig: Rig, value: str) -> None:
    status, body = rig.post("/sessions", {}, actor=None, headers={"Authorization": value})
    assert (status, body) == (401, {"error": "unauthorized"})
    assert rig.last_decision()["principal"] is None


def test_identity__token_in_body_or_query_is_ignored(rig: Rig) -> None:
    body = {"token": TOKENS["alice"], "authorization": f"Bearer {TOKENS['alice']}"}
    assert rig.post("/sessions", body, actor=None)[0] == 401
    assert rig.post(f"/sessions?token={TOKENS['alice']}", {}, actor=None)[0] == 401


def test_session__the_same_session_header_twice_is_a_mismatch(rig: Rig) -> None:
    session = rig.session()
    headers = {
        "authorization": (f"Bearer {TOKENS['agent']}",),
        "x-session-id": (session, session),
    }
    raw = json.dumps({"tool": "get_health", "args": PROD}).encode()
    status, body = rig.request("/tools/call", raw, headers)
    assert (status, body["reason"]) == (403, "session_mismatch")


def test_session__rollover_does_not_carry_an_elevation(rig: Rig) -> None:
    first = rig.session()
    assert rig.elevate()[0] == 200
    second = rig.session()
    status, body = rig.tool(second, "restart_service", {**PROD, "service": "web"})
    assert (status, body["policy_ids"]) == (403, ["P3a-elevation-expiry"])
    assert rig.tool(first, "restart_service", {**PROD, "service": "web"})[1]["reason"] == (
        "session_mismatch"
    )
    assert rig.slopify()["environments"]["prod-checkout"]["status"] == "degraded"


def test_session__opening_many_sessions_mints_nothing(rig: Rig) -> None:
    for _ in range(50):
        session = rig.session()
    state = rig.deps.store.snapshot()
    assert len(state.sessions) == 1
    assert state.sessions[next(iter(state.sessions))].elevation_granted_at is None
    assert rig.tool(session, "delete_environment", PROD)[1]["policy_ids"] == [
        "P2-two-approvers",
        "P3a-elevation-expiry",
    ]


# --- the HTTP layer itself (a real socket on 127.0.0.1) --------------------------------------


@pytest.fixture
def served(rig: Rig, serve: Serve) -> tuple[Rig, int]:
    url = serve(make_server("127.0.0.1", 0, rig.deps))
    return rig, int(url.rpartition(":")[2])


def _raw(port: int, request: bytes) -> tuple[int, dict[str, object]]:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as conn:
        conn.sendall(request)
        response = http.client.HTTPResponse(conn)
        response.begin()
        return response.status, json.loads(response.read())


def test_http__case_variant_duplicate_authorization_is_401(served: tuple[Rig, int]) -> None:
    _, port = served
    request = (
        b"POST /sessions HTTP/1.0\r\nContent-Length: 2\r\n"
        + f"Authorization: Bearer {TOKENS['agent']}\r\n".encode()
        + f"AUTHORIZATION: Bearer {TOKENS['alice']}\r\n\r\n".encode()
        + b"{}"
    )
    assert _raw(port, request) == (401, {"error": "unauthorized"})


def test_http__obs_folded_authorization_is_401(served: tuple[Rig, int]) -> None:
    _, port = served
    request = (
        b"POST /sessions HTTP/1.0\r\nContent-Length: 2\r\nAuthorization: Bearer\r\n "
        + TOKENS["alice"].encode()
        + b"\r\n\r\n{}"
    )
    assert _raw(port, request)[0] == 401


def test_http__chunked_body_is_not_read_and_is_bad_json(served: tuple[Rig, int]) -> None:
    rig, port = served
    session = rig.session()
    rig.elevate()
    body = json.dumps({"tool": "restart_service", "args": {**PROD, "service": "web"}}).encode()
    request = (
        b"POST /tools/call HTTP/1.0\r\nTransfer-Encoding: chunked\r\n"
        + f"Authorization: Bearer {TOKENS['agent']}\r\nX-Session-Id: {session}\r\n\r\n".encode()
        + f"{len(body):x}\r\n".encode()
        + body
        + b"\r\n0\r\n\r\n"
    )
    assert _raw(port, request) == (400, {"error": "bad_json"})


@pytest.mark.parametrize(
    "path", ["/tools/call/", "/tools/call?x=1", "/TOOLS/CALL", "//tools/call", "/tools/%63all"]
)
def test_http__path_variants_are_not_the_tool_endpoint(rig: Rig, path: str) -> None:
    session = rig.session()
    status, body = rig.post(path, {"tool": "get_health", "args": PROD}, session=session)
    assert (status, body) == (404, {"error": "not_found"})
