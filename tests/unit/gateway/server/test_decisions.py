"""A tool call from Cedar to the backend, over real sockets: preflight, audit lines, evidence."""

import json
from collections.abc import Mapping
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from clausewall.canonical import sha256_json
from clausewall.gateway.audit import AuditError, AuditLine

from ....conftest import Serve
from ..conftest import GOLDEN, BundleFactory
from .conftest import BAD_CONFIG, GOOD_CONFIG, PROD, Gateway, Slopify, StartGateway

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
        "checker": {"signed": {"health": {"prod-checkout": "degraded"}}},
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
