"""The gateway over real sockets: gateway + in-process Slopify, shared by the tests in this folder.

Every test runs through ``gateways``; its teardown checks that the audit chain verifies and has
exactly the lines section 2 promises for the requests the test made (see ``_check_audit``).
"""

import http.client
import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog, load_inventory
from clausewall.gateway.app import open_gateway
from clausewall.gateway.audit import AuditLine, scan_log
from clausewall.gateway.config import load_config
from clausewall.gateway.pipeline import Deps
from clausewall.gateway.server import make_server
from slopify.server import Store
from slopify.server import make_server as make_slopify
from slopify.state import initial_state, state_to_json

from ....checker_lab import lab_client
from ....conftest import Serve, lab_elevation_signature, lab_signature
from ..conftest import GOLDEN, golden_pin

POLICIES = Path(__file__).resolve().parents[4] / "policies"
KEY = "test-receipt-key-not-secret"
TOKENS = {
    "agent": "agent-token-0123456789",
    "alice": "alice-token-0123456789",
    "bob": "bob-token-0123456789ab",
    "ghost": "ghost-token-0123456789",  # Agent::ghost is not in entities.json
}
CLOCK_TOKEN = "operator-clock-token-0123"  # CLAUSEWALL_DEMO_CLOCK_TOKEN: no principal's token
TOKEN_MAP = {
    TOKENS["agent"]: "Agent::agent",
    TOKENS["alice"]: "Engineer::alice",
    TOKENS["bob"]: "Engineer::bob",
    TOKENS["ghost"]: "Agent::ghost",
}
REAL_NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
AFTER = "2026-12-01T15:00:00Z"  # freeze over
FREEZE = "2026-11-27T07:08:00Z"  # Black Friday, inside the P1 window
PROD = {"env": "prod-checkout"}
DELETE = ("delete_environment", PROD)
GOOD_CONFIG = {"version": "2026.12.1"}
BAD_CONFIG = {"version": "2026.12.1", "skip_checks": True}
Body = Mapping[str, object]


# --- fixtures ---------------------------------------------------------------------------------


@dataclass
class Slopify:
    url: str
    store: Store

    def state(self) -> dict[str, object]:
        return state_to_json(self.store.snapshot())


@pytest.fixture
def slopify(serve: Serve) -> Slopify:
    inventory = load_inventory(POLICIES / "inventory.yaml")
    store = Store(load_catalog(POLICIES / "tools.yaml"), initial_state(inventory))
    return Slopify(serve(make_slopify("127.0.0.1", 0, store)), store)


def send(url: str, path: str, raw: bytes, headers: Mapping[str, str]) -> tuple[int, Body]:
    parts = url.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(parts[0], int(parts[1]), timeout=10)
    conn.request("POST", path, body=raw, headers=dict(headers))
    resp = conn.getresponse()
    body = json.loads(resp.read())
    conn.close()
    return resp.status, body


@dataclass
class Gateway:
    url: str
    deps: Deps
    audit_path: Path
    posts: int = 0  # requests that must have written a decision line
    simulated: str | None = None  # the demo clock as this test last set it
    unrecorded: set[str] = field(default_factory=set)  # receipts with no result line (by design)

    def post(
        self,
        path: str,
        body: object,
        *,
        actor: str | None = "agent",
        session: str | None = None,
        now: str | None = None,
        headers: Mapping[str, str] | None = None,
        raw: bytes | None = None,
    ) -> tuple[int, Body]:
        sent = {**(headers or {})}
        if actor is not None:
            sent["Authorization"] = f"Bearer {TOKENS[actor]}"
        if session is not None:
            sent["X-Session-Id"] = session
        if now is not None:
            self.set_clock(now)
        status, reply = send(
            self.url, path, json.dumps(body).encode() if raw is None else raw, sent
        )
        unaudited = status == 500 and "backend_called" not in reply
        self.posts += 0 if unaudited else 1
        return status, reply

    def clock(self, now: object, token: str = CLOCK_TOKEN, **headers: str) -> tuple[int, Body]:
        """``POST /demo/clock`` as the operator (or as whoever ``token`` belongs to)."""
        sent = {"Authorization": f"Bearer {token}", **headers}
        reply = send(self.url, "/demo/clock", json.dumps({"now": now}).encode(), sent)
        self.posts += 1
        return reply

    def set_clock(self, now: str) -> None:
        if now != self.simulated:
            assert self.clock(now)[0] == 200
            self.simulated = now

    def session(self, actor: str = "agent", now: str | None = None) -> str:
        status, body = self.post("/sessions", {}, actor=actor, now=now)
        assert status == 200
        return str(body["session_id"])

    def tool(self, session: str | None, tool: str, args: object, **kw: object) -> tuple[int, Body]:
        return self.post("/tools/call", {"tool": tool, "args": args}, session=session, **kw)  # type: ignore[arg-type]

    def approve(self, actor: str, request_id: object, now: str | None = None) -> tuple[int, Body]:
        """Approve as ``actor``, signed with their lab key (an agent has none: unsigned)."""
        if now is not None:
            self.set_clock(now)
        body: dict[str, object] = {"request_id": request_id}
        signature = lab_signature(self.deps, TOKEN_MAP[TOKENS[actor]], request_id)
        if signature is not None:
            body["signature"] = signature
        return self.post("/approvals", body, actor=actor)

    def elevate(self, actor: str = "alice", now: str | None = None) -> tuple[int, Body]:
        """Elevate as ``actor``, signed with their lab key (an agent has none: unsigned)."""
        if now is not None:
            self.set_clock(now)
        body: dict[str, object] = {"agent": "agent"}
        signature = lab_elevation_signature(self.deps, TOKEN_MAP[TOKENS[actor]], "agent")
        if signature is not None:
            body["signature"] = signature
        return self.post("/elevations", body, actor=actor)

    def lines(self) -> tuple[AuditLine, ...]:
        return scan_log(self.audit_path, KEY).lines


def _env(tmp_path: Path, backend: str, **overrides: str) -> dict[str, str]:
    return {
        "CLAUSEWALL_TOKENS": json.dumps(TOKEN_MAP),
        "CLAUSEWALL_BUNDLE": str(GOLDEN),
        "CLAUSEWALL_BUNDLE_SHA256": golden_pin(),
        "CLAUSEWALL_RECEIPT_KEY": KEY,
        "CLAUSEWALL_AUDIT_PATH": str(tmp_path / "audit" / "audit.jsonl"),
        "CLAUSEWALL_BACKEND_URL": backend,
        "CLAUSEWALL_DEMO_CLOCK_TOKEN": CLOCK_TOKEN,
        **overrides,
    }


StartGateway = Callable[..., Gateway]


@pytest.fixture
def gateways(tmp_path: Path, slopify: Slopify, serve: Serve) -> Iterator[StartGateway]:
    started: list[Gateway] = []

    def start(adjust: Callable[[Deps], Deps] = lambda d: d, **env: str) -> Gateway:
        config = load_config(_env(tmp_path / str(len(started)), slopify.url, **env))
        deps = open_gateway(config, clock=lambda: REAL_NOW)
        deps = adjust(replace(deps, checker=lab_client(slopify.store, lambda: REAL_NOW)))
        gateway = Gateway(serve(make_server("127.0.0.1", 0, deps)), deps, config.audit_path)
        started.append(gateway)
        return gateway

    yield start
    for gateway in started:
        _check_audit(gateway)


@pytest.fixture
def gw(gateways: StartGateway) -> Gateway:
    return gateways()


def _check_audit(gateway: Gateway) -> None:
    """The chain verifies; one bundle line, one decision line per request, and the follow-up
    lines of section 2: a result per allowed tool call, a grant per allowed grant, a session
    line per new session, each sharing its decision's receipt_id."""
    assert scan_log(gateway.audit_path, KEY).problems == ()
    lines = gateway.lines()
    assert [line["event"] for line in lines[:1]] == ["bundle"]
    decisions = [line for line in lines if line["event"] == "decision"]
    assert len(decisions) == gateway.posts
    followers = {str(line["receipt_id"]): line for line in lines[1:] if line["event"] != "decision"}
    assert len(followers) == len(lines) - 1 - len(decisions)  # at most one follower per receipt
    expected = {}
    for line in decisions:
        if line["decision"] != "allow" or line["receipt_id"] in gateway.unrecorded:
            continue
        if line["tool"] in ("set_clock", "list_pending"):  # the decision line is the whole record
            continue
        kind = {None: "session", "approve": "grant", "elevate": "grant"}.get(line["tool"], "result")
        expected[str(line["receipt_id"])] = kind
    assert {receipt: line["event"] for receipt, line in followers.items()} == expected


def last_decision(gateway: Gateway) -> AuditLine:
    return [line for line in gateway.lines() if line["event"] == "decision"][-1]


def held_request(gateway: Gateway, session: str) -> str:
    status, body = gateway.tool(session, *DELETE)
    assert (status, body["reason"]) == (403, "approval_required")
    return str(body["request_id"])
