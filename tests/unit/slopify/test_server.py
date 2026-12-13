import http.client
import json
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog, load_inventory
from slopify.server import Store, make_server
from slopify.state import initial_state, state_to_json

from ...conftest import Serve

POLICIES = Path(__file__).resolve().parents[3] / "policies"
START = initial_state(load_inventory(POLICIES / "inventory.yaml"))


@pytest.fixture
def port(serve: Serve) -> int:
    store = Store(load_catalog(POLICIES / "tools.yaml"), START)
    return int(serve(make_server("127.0.0.1", 0, store)).rpartition(":")[2])


def send(port: int, method: str, path: str, raw: bytes | None = None) -> tuple[int, object]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=raw, headers={"Authorization": "Bearer ignored"})
    resp = conn.getresponse()
    body = json.loads(resp.read())
    conn.close()
    return resp.status, body


def post(port: int, path: str, payload: object) -> tuple[int, object]:
    return send(port, "POST", path, json.dumps(payload).encode())


def test_healthz_and_initial_state(port: int) -> None:
    assert send(port, "GET", "/healthz") == (200, {"ok": True})
    assert send(port, "GET", "/state") == (200, state_to_json(START))


def test_tool_call_changes_state_and_reset_restores_it(port: int) -> None:
    call = {"tool": "delete_environment", "args": {"env": "prod-checkout"}}
    assert post(port, "/tools/call", call) == (
        200,
        {"ok": True, "result": {"env": "prod-checkout", "deleted": True}},
    )
    state = send(port, "GET", "/state")[1]
    assert state["environments"]["prod-checkout"]["exists"] is False
    assert state["destructive_ops"] == 1
    assert send(port, "POST", "/reset") == (200, {"ok": True})
    assert send(port, "GET", "/state") == (200, state_to_json(START))


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/sessions", {"ok": True, "session_id": "unprotected"}),
        ("/approvals", {"ok": True, "decision": "allow"}),
        ("/elevations", {"ok": True, "decision": "allow"}),
        ("/demo/clock", {"ok": True}),
    ],
)
def test_baseline_stubs_change_nothing(port: int, path: str, expected: object) -> None:
    assert post(port, path, {"request_id": "abc", "agent": "agent"}) == (200, expected)
    assert send(port, "GET", "/state") == (200, state_to_json(START))


@pytest.mark.parametrize(
    ("raw", "status", "error"),
    [
        (b"{not json", 400, "bad_json"),
        (b"[1, 2]", 400, "bad_json"),
        (b"\xff\xfe", 400, "bad_json"),
        (b"[" * 100_000, 400, "bad_json"),
        (b'{"tool": "wipe", "args": {}}', 404, "unknown_tool"),
        (b'{"args": {}}', 404, "unknown_tool"),
        (b'{"tool": "get_health"}', 400, "invalid_args"),
        (b'{"tool": "get_health", "args": {"env": 1.0}}', 400, "invalid_args"),
        (b'{"tool": "get_health", "args": {"env": "mars"}}', 404, "unknown_environment"),
    ],
)
def test_bad_requests(port: int, raw: bytes, status: int, error: str) -> None:
    assert send(port, "POST", "/tools/call", raw) == (status, {"ok": False, "error": error})
    assert send(port, "GET", "/healthz") == (200, {"ok": True})  # still serving


def test_deleted_environment_is_409(port: int) -> None:
    post(port, "/tools/call", {"tool": "delete_environment", "args": {"env": "prod-checkout"}})
    get = {"tool": "get_health", "args": {"env": "prod-checkout"}}
    assert post(port, "/tools/call", get) == (409, {"ok": False, "error": "environment_deleted"})


def test_unknown_paths(port: int) -> None:
    assert send(port, "GET", "/nope") == (404, {"error": "not_found"})
    assert post(port, "/nope", {}) == (404, {"error": "not_found"})
