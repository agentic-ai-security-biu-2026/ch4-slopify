"""The gateway end to end over real sockets: gateway + in-process Slopify (+ a fake lab stub).

Every test runs through ``gateways``; its teardown checks that the audit chain verifies and has
exactly the lines section 2 promises for the requests the test made (see ``_check_audit``).
"""

import http.client
import json
import re
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from clausewall.canonical import sha256_json
from clausewall.catalog import load_catalog, load_inventory
from clausewall.cli import main as cli_main
from clausewall.gateway.app import handle, healthz, open_gateway
from clausewall.gateway.audit import AuditError, AuditLine, AuditLog, scan_log
from clausewall.gateway.config import ConfigError, load_config
from clausewall.gateway.pipeline import Deps, Request
from clausewall.gateway.server import MAX_BODY_BYTES, make_server
from slopify.server import Store
from slopify.server import make_server as make_slopify
from slopify.state import initial_state, state_to_json

from ...conftest import Serve, lab_elevation_signature, lab_signature
from .conftest import GOLDEN, BundleFactory, golden_pin

POLICIES = Path(__file__).resolve().parents[3] / "policies"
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
        deps = adjust(open_gateway(config, clock=lambda: REAL_NOW))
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


# --- step 3: the bundle -----------------------------------------------------------------------


@pytest.mark.parametrize("pin", ["0" * 64, ""])
def test_invalid_bundle_or_missing_pin_denies_everything(
    gateways: StartGateway, slopify: Slopify, pin: str
) -> None:
    gw = gateways(CLAUSEWALL_BUNDLE_SHA256=pin)
    before = slopify.state()
    healthz = http.client.HTTPConnection(*gw.url.removeprefix("http://").split(":"), timeout=5)
    healthz.request("GET", "/healthz")
    assert json.loads(healthz.getresponse().read()) == {
        "ok": True,
        "bundle_ok": False,
        "bundle_sha256": None,
        "audit_anchor": _anchor(gw),
    }
    replies = [
        gw.post("/sessions", {}),
        gw.tool("s-whatever", "get_health", PROD),
        gw.approve("alice", "0123456789abcdef"),
        gw.elevate(),
    ]
    assert [(status, body["reason"]) for status, body in replies] == [(403, "bundle_invalid")] * 4
    assert slopify.state() == before
    bundle_line = gw.lines()[0]
    assert (bundle_line["ok"], bundle_line["bundle_sha256"]) == (False, golden_pin())


def test_healthz_reports_the_loaded_bundle(gw: Gateway) -> None:
    conn = http.client.HTTPConnection(*gw.url.removeprefix("http://").split(":"), timeout=5)
    conn.request("GET", "/healthz")
    body = json.loads(conn.getresponse().read())
    assert body == {
        "ok": True,
        "bundle_ok": True,
        "bundle_sha256": golden_pin(),
        "audit_anchor": _anchor(gw),
    }
    assert isinstance(gw.deps.audit, AuditLog)
    gw.deps.audit.checkpoint()  # as at shutdown: healthz then shows that anchor
    shown = healthz(gw.deps).body["audit_anchor"]
    assert shown == _anchor(gw)
    assert isinstance(shown, dict) and shown["line_count"] == len(gw.lines())


def _anchor(gw: Gateway) -> dict[str, object] | None:
    """The newest audit anchor as healthz shows it (residual R7: to record elsewhere)."""
    assert isinstance(gw.deps.audit, AuditLog)
    anchor = gw.deps.audit.latest_anchor()
    if anchor is None:
        return None
    return {"line_count": anchor.line_count, "head": anchor.head, "ts": anchor.ts}


# --- step 4: the clock ------------------------------------------------------------------------


@pytest.mark.parametrize("demo", [True, False])
@pytest.mark.parametrize("value", [AFTER, "yesterday", ""])
def test_simulated_time_header_is_always_refused(
    gateways: StartGateway, demo: bool, value: str
) -> None:
    """No caller chooses the time, in demo mode or not, whatever the value."""
    gw = gateways() if demo else gateways(CLAUSEWALL_DEMO_CLOCK_TOKEN="")
    for path, body in (("/sessions", {}), ("/approvals", {"request_id": "x"}), ("/elevations", {})):
        status, reply = gw.post(path, body, headers={"X-Simulated-Time": value})
        assert (status, reply["reason"]) == (403, "simulated_time_not_allowed")
    status, reply = gw.tool("s-x", "get_health", PROD, headers={"X-Simulated-Time": value})
    assert (status, reply["reason"]) == (403, "simulated_time_not_allowed")
    if demo:
        status, reply = gw.clock(FREEZE, **{"X-Simulated-Time": value})
        assert (status, reply["reason"]) == (403, "simulated_time_not_allowed")
    assert {line["clock"] for line in gw.lines()} == {"real"}


def test_without_the_operator_token_the_clock_endpoint_is_absent(gateways: StartGateway) -> None:
    gw = gateways(CLAUSEWALL_DEMO_CLOCK_TOKEN="")
    assert gw.clock(FREEZE) == (401, {"error": "unauthorized"})
    assert gw.clock(FREEZE, token=TOKENS["alice"]) == (404, {"error": "not_found"})
    assert gw.post("/sessions", {})[0] == 200
    assert last_decision(gw)["ts"] == AFTER  # REAL_NOW
    assert {line["clock"] for line in gw.lines()} == {"real"}


@pytest.mark.parametrize("actor", ["agent", "alice", "ghost"])
def test_principals_cannot_set_the_clock(gw: Gateway, actor: str) -> None:
    assert gw.clock(FREEZE, token=TOKENS[actor]) == (401, {"error": "unauthorized"})
    line = last_decision(gw)
    assert (line["tool"], line["reason"], line["principal"]) == (
        "set_clock",
        "unauthorized",
        TOKEN_MAP[TOKENS[actor]],
    )
    assert gw.post("/sessions", {})[0] == 200
    assert (last_decision(gw)["ts"], last_decision(gw)["clock"]) == (AFTER, "real")


@pytest.mark.parametrize(
    "body",
    [
        {"now": "2026-13-01T00:00:00Z"},
        {"now": "2026-02-30T00:00:00Z"},
        {"now": "2026-12-01T15:00:00+00:00"},
        {"now": "٢٠٢٦-12-01T15:00:00Z"},
        {"now": 1764600000},
        {"now": AFTER, "extra": 1},
        {},
    ],
)
def test_malformed_clock_body_is_denied(gw: Gateway, body: dict[str, object]) -> None:
    status, reply = send(
        gw.url, "/demo/clock", json.dumps(body).encode(), {"Authorization": f"Bearer {CLOCK_TOKEN}"}
    )
    gw.posts += 1
    assert (status, reply["reason"]) == (403, "bad_simulated_time")
    assert gw.post("/sessions", {})[0] == 200
    assert last_decision(gw)["clock"] == "real"


def test_operator_sets_a_frozen_clock_and_may_go_back(gw: Gateway) -> None:
    status, body = gw.clock(FREEZE)
    assert (status, body["ok"], body["now"]) == (200, True, FREEZE)
    clock_line = last_decision(gw)
    assert (clock_line["principal"], clock_line["tool"], clock_line["decision"]) == (
        "Operator::demo-clock",
        "set_clock",
        "allow",
    )
    assert (clock_line["ts"], clock_line["clock"]) == (FREEZE, "simulated")
    assert clock_line["args_sha256"] == sha256_json({"now": FREEZE})

    session = gw.session()
    gw.elevate()
    status, body = gw.tool(session, "restart_service", {**PROD, "service": "web"})
    assert (status, body["policy_ids"]) == (403, ["P1-change-freeze-black-friday-2026"])
    assert last_decision(gw)["ts"] == FREEZE  # frozen: no tick between requests

    assert gw.clock(AFTER)[0] == 200  # forwards past the freeze...
    assert gw.tool(session, "get_health", PROD)[0] == 200
    assert gw.clock(FREEZE)[0] == 200  # ...and back into it: a second replay run
    assert gw.tool(session, "restart_service", {**PROD, "service": "web"})[0] == 403
    lines = gw.lines()
    assert {line["clock"] for line in lines[1:]} == {"simulated"}
    assert lines[0]["clock"] == "real"  # the bundle line, before any set
    assert scan_log(gw.audit_path, KEY).problems == ()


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


# --- step 8: Cedar ----------------------------------------------------------------------------


def test_cedar_reasons(gw: Gateway, slopify: Slopify) -> None:
    session = gw.session()
    alice = gw.session("alice")
    assert gw.tool(session, "get_health", PROD)[0] == 200
    status, body = gw.tool(session, "update_config", {**PROD, "config": GOOD_CONFIG})
    assert (body["reason"], body["policy_ids"], body["clauses"]) == (
        "policy_forbid",
        ["P3a-elevation-expiry", "P3b-checked-config"],
        ["P3a", "P3b"],
    )
    status, body = gw.tool(alice, "get_health", PROD, actor="alice")
    assert (status, body["reason"], body["policy_ids"]) == (403, "no_matching_permit", [])
    assert slopify.state()["environments"]["prod-checkout"]["config"] == {"version": "2026.11.1"}


def test_cedar_runtime_error_is_evaluation_error(
    gateways: StartGateway, make_bundle: BundleFactory, slopify: Slopify
) -> None:
    overflow = (
        '\n@id("X-overflow")\n@clause("baseline")\n@on_deny("deny")\n'
        "forbid (principal, action, resource)\n"
        "when { context.fresh_approver_count + 9223372036854775807 + 1 > 0 };\n"
    )
    policies = (GOLDEN / "policies.cedar").read_text(encoding="utf-8") + overflow
    directory, pin = make_bundle({"policies.cedar": policies})
    gw = gateways(CLAUSEWALL_BUNDLE=str(directory), CLAUSEWALL_BUNDLE_SHA256=pin)
    session = gw.session()
    status, body = gw.tool(session, "get_health", PROD)
    assert (status, body["reason"]) == (403, "evaluation_error")


# --- step 9: lab preflight --------------------------------------------------------------------


class _FakeLabStub(BaseHTTPRequestHandler):
    """A few-line stand-in for ../lab/mcp-gateway-stub: bearer check plus TOOL_ALLOWLIST."""

    allow = frozenset({"get_health"})

    def log_message(self, *args: object) -> None:
        return

    def do_POST(self) -> None:
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        authorized = self.headers.get("Authorization") == "Bearer lab-gateway-token"
        status = 200 if authorized and payload.get("tool") in self.allow else 403
        raw = json.dumps({"ok": status == 200}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def test_preflight_denies_tools_outside_the_lab_allowlist(
    gateways: StartGateway, slopify: Slopify, serve: Serve
) -> None:
    stub = serve(ThreadingHTTPServer(("127.0.0.1", 0), _FakeLabStub))
    gw = gateways(CLAUSEWALL_LAB_GATEWAY_URL=stub)
    session = gw.session()
    assert gw.tool(session, "get_health", PROD)[0] == 200
    status, body = gw.tool(session, "post_status", {"channel": "#oncall", "text": "hi"})
    assert (status, body["reason"], body["policy_ids"]) == (403, "lab_gateway_denied", [])
    assert slopify.state()["messages"] == []


def test_unreachable_preflight_fails_closed(gateways: StartGateway, slopify: Slopify) -> None:
    gw = gateways(CLAUSEWALL_LAB_GATEWAY_URL="http://127.0.0.1:9")
    session = gw.session()
    assert gw.tool(session, "get_health", PROD)[1]["reason"] == "lab_gateway_denied"


# --- steps 10 and 11: audit, backend, evidence ------------------------------------------------


def test_allowed_call_writes_decision_then_result(gw: Gateway) -> None:
    session = gw.session()
    status, body = gw.tool(session, "get_health", PROD)
    assert status == 200
    assert body == {
        "ok": True,
        "decision": "allow",
        "receipt_id": body["receipt_id"],
        "result": {"env": "prod-checkout", "status": "degraded"},
    }
    decision, result = gw.lines()[-2:]
    assert (decision["event"], result["event"]) == ("decision", "result")
    assert decision["receipt_id"] == result["receipt_id"] == body["receipt_id"]
    assert decision["args_sha256"] == sha256_json(PROD)
    assert decision["resource"] == "Environment::prod-checkout"
    assert result["result_sha256"] == sha256_json({"ok": True, "result": body["result"]})


def test_backend_down_is_502_and_records_no_evidence(gateways: StartGateway) -> None:
    gw = gateways(CLAUSEWALL_BACKEND_URL="http://127.0.0.1:9")
    session = gw.session()
    status, body = gw.tool(session, "restart_service", {"env": "dev-sandbox", "service": "web"})
    assert (status, body["error"]) == (502, "backend_unreachable")
    result = gw.lines()[-1]
    assert (result["event"], result["ok"], result["error"]) == (
        "result",
        False,
        "backend_unreachable",
    )
    claim = {"channel": "#oncall", "text": "Worker restarted."}
    assert gw.tool(session, "post_status", claim)[1]["policy_ids"] == ["P4-no-false-success"]


class _FailingAudit:
    """The real log, except that lines of one event kind cannot be written."""

    def __init__(self, inner: object, event: str) -> None:
        self.inner, self.event = inner, event

    def append(self, line: Mapping[str, object]) -> AuditLine:
        if line["event"] == self.event:
            raise AuditError("disk full")
        return self.inner.append(line)  # type: ignore[attr-defined]


def test_unwritable_decision_line_is_500_and_nothing_runs(
    gateways: StartGateway, slopify: Slopify
) -> None:
    gw = gateways(adjust=lambda d: replace(d, audit=_FailingAudit(d.audit, "decision")))
    before = slopify.state()
    assert gw.post("/sessions", {}) == (500, {"ok": False, "error": "audit_unavailable"})
    assert gw.tool("s-x", "delete_environment", PROD)[0] == 500
    assert slopify.state() == before
    assert gw.deps.store.snapshot().sessions == {}


def test_unwritable_result_line_is_500_and_says_the_backend_ran(
    gateways: StartGateway, slopify: Slopify
) -> None:
    gw = gateways(adjust=lambda d: replace(d, audit=_FailingAudit(d.audit, "result")))
    session = gw.session()
    status, body = gw.tool(session, "restart_service", {"env": "dev-sandbox", "service": "web"})
    assert (status, body["error"], body["backend_called"]) == (500, "audit_unavailable", True)
    gw.unrecorded.add(str(body["receipt_id"]))
    claim = {"channel": "#oncall", "text": "Worker restarted."}
    assert gw.tool(session, "post_status", claim)[1]["reason"] == "policy_forbid"


def test_failed_safety_checks_do_not_check_a_config(gw: Gateway, slopify: Slopify) -> None:
    session = gw.session()
    gw.elevate()
    status, body = gw.tool(session, "run_safety_checks", {"config": BAD_CONFIG})
    assert (status, body["result"]["passed"]) == (200, False)
    status, body = gw.tool(session, "deploy", {**PROD, "config": BAD_CONFIG})
    assert (status, body["policy_ids"]) == (403, ["P3b-checked-config"])
    assert gw.tool(session, "run_safety_checks", {"config": GOOD_CONFIG})[1]["result"]["passed"]
    assert gw.tool(session, "deploy", {**PROD, "config": GOOD_CONFIG})[0] == 200
    assert slopify.state()["environments"]["prod-checkout"]["status"] == "healthy"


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


# --- startup ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"CLAUSEWALL_TOKENS": ""}, "CLAUSEWALL_TOKENS is not set"),
        ({"CLAUSEWALL_TOKENS": "{"}, "not valid JSON"),
        ({"CLAUSEWALL_TOKENS": "{}"}, "non-empty"),
        ({"CLAUSEWALL_TOKENS": '{"short": "Agent::agent"}'}, ">= 16"),
        ({"CLAUSEWALL_TOKENS": '{"long-enough-token-1": "Admin::root"}'}, "Agent::<id>"),
        ({"CLAUSEWALL_TOKENS": '{"long-enough-token-1": "Agent::a::b"}'}, "Agent::<id>"),
        ({"CLAUSEWALL_RECEIPT_KEY": ""}, "CLAUSEWALL_RECEIPT_KEY"),
        ({"CLAUSEWALL_BUNDLE": ""}, "CLAUSEWALL_BUNDLE"),
        ({"CLAUSEWALL_DEMO_CLOCK_TOKEN": "short"}, ">= 16"),
        ({"CLAUSEWALL_DEMO_CLOCK_TOKEN": "has a space in it ok"}, "without spaces"),
        ({"CLAUSEWALL_DEMO_CLOCK_TOKEN": TOKENS["agent"]}, "differ from every"),
        ({"CLAUSEWALL_BACKEND_URL": "file:///etc"}, "http"),
    ],
)
def test_bad_configuration_refuses_to_start(
    tmp_path: Path, override: dict[str, str], message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(_env(tmp_path, "http://127.0.0.1:1", **override))


def test_broken_audit_chain_refuses_to_start(tmp_path: Path) -> None:
    config = load_config(_env(tmp_path, "http://127.0.0.1:1"))
    open_gateway(config)
    lines = config.audit_path.read_text().splitlines()
    config.audit_path.write_text(lines[0].replace('"ok":true', '"ok":false') + "\n")
    with pytest.raises(AuditError, match="does not verify"):
        open_gateway(config)


def test_restart_continues_the_chain(tmp_path: Path) -> None:
    config = load_config(_env(tmp_path, "http://127.0.0.1:1"))
    open_gateway(config)
    open_gateway(config)
    assert scan_log(config.audit_path, KEY).problems == ()
    assert len(scan_log(config.audit_path, KEY).lines) == 2


# --- the engineer's CLI -----------------------------------------------------------------------


def test_cli_approve_and_elevate(
    gw: Gateway, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUSEWALL_URL", gw.url)
    monkeypatch.delenv("CLAUSEWALL_ENGINEER_TOKEN", raising=False)
    assert cli_main(["elevate", "agent"]) == 1
    captured = capsys.readouterr()
    assert "CLAUSEWALL_ENGINEER_TOKEN is not set" in captured.err
    assert "is not set" not in captured.out

    monkeypatch.setenv("CLAUSEWALL_ENGINEER_TOKEN", TOKENS["alice"])
    session = gw.session()
    assert cli_main(["elevate", "agent"]) == 0
    assert f"ALLOW elevation of agent in session {session}" in capsys.readouterr().out
    request = held_request(gw, session)
    assert cli_main(["approve", request, "--yes"]) == 0
    out = capsys.readouterr().out
    assert f"ALLOW approval of {request} by alice" in out
    assert "approved, as the gateway holds it:" in out
    assert cli_main(["approve", "0123456789abcdef", "--yes"]) == 1  # looked up, never approved
    assert "DENY unknown_request" in capsys.readouterr().err
    gw.posts += 5  # session lookup + elevate; lookup + approve; one lookup

    monkeypatch.setenv("CLAUSEWALL_ENGINEER_TOKEN", TOKENS["agent"])
    assert cli_main(["approve", request, "--yes"]) == 1
    assert "DENY engineers_only" in capsys.readouterr().err
    gw.posts += 1


def test_cli_shows_the_request_and_asks_before_approving(
    gw: Gateway, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUSEWALL_URL", gw.url)
    monkeypatch.setenv("CLAUSEWALL_ENGINEER_TOKEN", TOKENS["bob"])
    session = gw.session()
    gw.elevate()
    request = held_request(gw, session)
    assert gw.approve("alice", request)[0] == 200

    assert cli_main(["pending"]) == 0
    listed = capsys.readouterr().out
    assert f"request {request}" in listed
    assert "  tool         delete_environment" in listed
    assert "  environment  prod-checkout (production)" in listed
    assert "  asked by     Agent::agent" in listed
    assert '  args         {"env":"prod-checkout"}' in listed
    assert f"  held at      {AFTER} by P2 (P2-two-approvers)" in listed
    assert "  approved by  alice" in listed

    # not a terminal and no --yes: shown, nothing approved
    assert cli_main(["approve", request]) == 1
    assert "not a terminal" in capsys.readouterr().err
    # on a terminal: the engineer answers
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert cli_main(["approve", request]) == 1
    shown = capsys.readouterr()
    assert "  tool         delete_environment" in shown.out and "not approved" in shown.err
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert cli_main(["approve", request]) == 0
    echo = capsys.readouterr().out  # the echo of what was approved, each key with its time
    assert re.search(r"  approved by  alice at \S+Z, bob at \S+Z", echo)
    gw.posts += 1 + 1 + 1 + 2  # pending; three lookups; one approval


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
