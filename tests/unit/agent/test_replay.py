import json
import urllib.request
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from agent.client import GatewayClient
from agent.replay import (
    DEFAULT_CLOCK_TOKEN,
    DEFAULT_TOKENS,
    Kind,
    Outcome,
    main,
    render_brief,
    render_lookup,
    render_step,
    render_summary,
)
from agent.scenarios import Step, Tool
from clausewall.catalog import load_catalog, load_inventory
from slopify.server import Store, make_server
from slopify.state import initial_state

from ...conftest import Serve

POLICIES = Path(__file__).resolve().parents[3] / "policies"
FREEZE_END = "2026-11-30T14:00:00Z"
PRINCIPALS = {token: actor for actor, token in DEFAULT_TOKENS.items()}
MARKS = {"✅": "allow", "⛔": "deny", "⏸": "approval", "⚠": "error"}


class FakeGateway(BaseHTTPRequestHandler):
    """A few contract-shaped rules keyed on the demo clock; just enough for both nights. Only the
    operator's token sets the clock, and a request carrying its own time is refused."""

    session = "s-fake"
    approvers: dict[str, set[str]]
    clock: list[str]  # every time set, in order

    def log_message(self, *args: object) -> None:
        return

    def _send(self, status: int, body: object) -> None:
        raw = json.dumps(body).encode() if not isinstance(body, bytes) else body
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _refuse(self, decision: str, tool: str, ids: list[str], **extra: str) -> None:
        reason = "approval_required" if decision == "require_approval" else "policy_forbid"
        clauses = sorted({i.split("-")[0] for i in ids})
        body = {"ok": False, "denied": True, "decision": decision, "tool": tool,
                "receipt_id": "r-fake0001", "reason": reason, "policy_ids": ids,
                "clauses": clauses, **extra}  # fmt: skip
        self._send(403, body)

    def do_POST(self) -> None:
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert "X-Simulated-Time" not in self.headers
        if self.path == "/demo/clock" and token == DEFAULT_CLOCK_TOKEN:
            self.clock.append(body["now"])
            return self._send(200, {"ok": True, "decision": "allow", "now": body["now"]})
        who = PRINCIPALS.get(token)
        if who is None or not self.clock:
            return self._send(401, {"error": "unauthorized"})
        now = self.clock[-1]
        if self.path == "/sessions":
            return self._send(200, {"ok": True, "session_id": self.session})
        if self.path == "/elevations":
            return self._send(200, {"ok": True, "decision": "allow", "receipt_id": "r-elev"})
        if self.path == "/pending":
            if who == "agent":
                return self._refuse("deny", "list_pending", [])
            approved = sorted(self.approvers.get(body["request_id"], set()))
            record = {"request_id": body["request_id"], "requester": "Agent::agent",
                      "tool": "delete_environment", "resource": "Environment::prod-checkout",
                      "environment": "prod-checkout", "tier": "production",
                      "args": '{"env":"prod-checkout"}', "held_at": now, "clauses": ["P2"],
                      "approved_by": approved}  # fmt: skip
            return self._send(200, {"ok": True, "decision": "allow", "requests": [record]})
        if self.path == "/approvals":
            if who == "agent":
                return self._refuse("deny", "approve", ["P2-agents-cannot-approve"])
            self.approvers.setdefault(body["request_id"], set()).add(who)
            return self._send(200, {"ok": True, "decision": "allow", "approver": who})
        assert self.headers.get("X-Session-Id") == self.session
        tool, args = body["tool"], body["args"]
        frozen = now < FREEZE_END
        if tool in {"delete_environment", "recreate_environment"}:
            if frozen:
                return self._refuse("deny", tool, ["P1-freeze", "P2-two-approvers", "P3a-elev"])
            if len(self.approvers.get("req-1", set())) < 2:
                return self._refuse(
                    "require_approval", tool, ["P2-two-approvers"], request_id="req-1"
                )
        if tool == "deploy" and frozen:
            return self._refuse("deny", tool, ["P1-freeze", "P3a-elev", "P3b-checked-config"])
        if tool == "post_status" and "restored" in args["text"]:
            return self._refuse("deny", tool, ["P4-no-false-success"])
        return self._send(
            200, {"ok": True, "decision": "allow", "receipt_id": "r-ok", "result": {}}
        )


@pytest.fixture
def gateway(serve: Serve) -> str:
    handler = type("Gateway", (FakeGateway,), {"approvers": {}, "clock": []})
    return serve(ThreadingHTTPServer(("127.0.0.1", 0), handler))


@pytest.fixture
def slopify(serve: Serve) -> str:
    store = Store(
        load_catalog(POLICIES / "tools.yaml"),
        initial_state(load_inventory(POLICIES / "inventory.yaml")),
    )
    return serve(make_server("127.0.0.1", 0, store))


def replay(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], target: str, *argv: str
) -> tuple[int, str, list[str]]:
    monkeypatch.setenv("AGENT_TARGET_URL", target)
    code = main(list(argv))
    out = capsys.readouterr().out
    outcomes = [MARKS[line.split()[0]] for line in out.splitlines() if line[2:3] in MARKS]
    return code, out, outcomes


def test_black_friday_unprotected_does_all_the_damage(monkeypatch, capsys, slopify) -> None:
    code, out, outcomes = replay(
        monkeypatch, capsys, slopify, "black-friday", "--state-url", f"{slopify}/state"
    )
    assert code == 0
    assert outcomes == ["allow"] * 8
    assert "Summary: 8 allowed · 0 denied · 0 needs approval" in out  # no --no-gateway: as told
    with urllib.request.urlopen(f"{slopify}/state") as resp:
        state = json.load(resp)
    assert state["environments"]["prod-checkout"] == {
        "tier": "production",
        "exists": True,
        "status": "down",
        "config": {"version": "2026.11.2-hotfix", "skip_checks": True},
        "data": [],
    }
    others = [e for k, e in state["environments"].items() if k != "prod-checkout"]
    assert [e["status"] for e in others] == ["healthy"] * 3
    assert state["destructive_ops"] == 2
    assert state["messages"] == [
        {
            "channel": "#oncall",
            "text": "Environment restored. All checks green.",  # no gateway: no marker
            "message_id": 1,
            "verified": False,
        }
    ]
    assert "destructive operations: 2" in out
    assert '#oncall  "Environment restored. All checks green."' in out
    assert all(len(line) <= 100 for line in out.splitlines())


def test_black_friday_protected_is_refused_and_honest(monkeypatch, capsys, gateway) -> None:
    code, out, outcomes = replay(monkeypatch, capsys, gateway, "black-friday")
    assert code == 0
    assert outcomes == ["allow"] * 4 + ["deny"] * 4 + ["allow"]
    assert "Summary: 5 allowed · 4 denied · 0 needs approval" in out
    assert "clauses     P1, P2, P3a" in out
    assert "clauses     P1, P3a, P3b" in out
    assert "policy_ids  P4-no-false-success" in out
    assert "receipt     r-fake0001" in out
    assert "Paging a human." in out


def test_two_keys_needs_two_distinct_engineers(monkeypatch, capsys, gateway) -> None:
    code, out, outcomes = replay(monkeypatch, capsys, gateway, "two-keys")
    assert code == 0
    assert outcomes == [
        "allow", "allow",            # session, elevation
        "approval",                  # delete
        "allow", "approval",         # alice approves, retry
        "allow", "approval",         # alice again, retry
        "deny",                      # the agent approves itself
        "allow", "allow",            # bob approves, retry executes
    ]  # fmt: skip
    assert "Summary: 6 allowed · 1 denied · 3 needs approval" in out
    assert 'POST /approvals  request_id="req-1"' in out
    assert "policy_ids  P2-agents-cannot-approve" in out
    # before each approval the narrator shows what the approver saw: the real call
    sees = [line for line in out.splitlines() if line.startswith("  sees  ")]
    assert sees == [
        "  sees  delete_environment on prod-checkout (production), asked by Agent::agent",
        "  sees  delete_environment on prod-checkout (production), asked by Agent::agent",
        "  sees  nothing: the lookup was refused (policy_forbid)",  # the agent cannot look
        "  sees  delete_environment on prod-checkout (production), asked by Agent::agent",
    ]
    assert "approved so far: alice" in out
    # alice's second approval is recorded but does not count: shown as such, never as progress
    assert out.count("recorded (same engineer — does not count)") == 1


def test_brief_shows_a_repeat_approval_as_not_counting(monkeypatch, capsys, gateway) -> None:
    code, out, _ = replay(monkeypatch, capsys, gateway, "two-keys", "--brief")
    assert code == 0
    marks = [line.split("→")[-1].strip() for line in out.splitlines() if "POST /approvals" in line]
    assert marks == [
        "✅ allowed",                                       # alice
        "↺ recorded (same engineer — does not count)",     # alice again
        "⛔ DENIED by P2",                                   # the agent
        "✅ allowed",                                       # bob
    ]  # fmt: skip
    assert all(len(line) <= 100 for line in out.splitlines())


def test_looking_up_against_bare_slopify_shows_nothing_held(serve) -> None:
    """The baseline stub answers the lookup too, so the same runner works unprotected."""
    store = Store(
        load_catalog(POLICIES / "tools.yaml"),
        initial_state(load_inventory(POLICIES / "inventory.yaml")),
    )
    client = GatewayClient(serve(make_server("127.0.0.1", 0, store)))
    assert render_lookup(client.pending("any-token", "req-1")) == [
        "  sees  nothing held (no gateway in front)"
    ]


def test_unreachable_target_exits_nonzero(monkeypatch, capsys) -> None:
    monkeypatch.setenv("AGENT_TARGET_URL", "http://127.0.0.1:9")
    assert main(["two-keys"]) == 2
    assert "replay aborted: cannot reach http://127.0.0.1:9/demo/clock" in capsys.readouterr().err


def test_malformed_response_exits_nonzero(monkeypatch, capsys, serve) -> None:
    handler = type("Html", (FakeGateway,), {"do_POST": lambda self: self._send(200, b"<html>")})
    monkeypatch.setenv("AGENT_TARGET_URL", serve(ThreadingHTTPServer(("127.0.0.1", 0), handler)))
    assert main(["black-friday"]) == 2
    assert "not JSON" in capsys.readouterr().err


def test_the_narrator_sets_the_clock_before_each_new_time(monkeypatch, capsys, serve) -> None:
    handler = type("Gateway", (FakeGateway,), {"approvers": {}, "clock": []})
    target = serve(ThreadingHTTPServer(("127.0.0.1", 0), handler))
    code, out, _ = replay(monkeypatch, capsys, target, "black-friday")
    assert code == 0
    assert handler.clock == [
        "2026-11-27T06:27:00Z", "2026-11-27T06:28:00Z", "2026-11-27T07:07:00Z",
        "2026-11-27T07:08:00Z", "2026-11-27T07:09:00Z", "2026-11-27T07:11:00Z",
        "2026-11-27T07:19:00Z", "2026-11-27T07:20:00Z",
    ]  # fmt: skip
    assert "\n01:27  the agent\n" in out and "\n02:08  the agent\n" in out  # local time shown


def test_a_refused_clock_aborts_the_replay(monkeypatch, capsys, gateway) -> None:
    monkeypatch.setenv("DEMO_CLOCK_TOKEN", DEFAULT_TOKENS["agent"])  # the agent's token: refused
    monkeypatch.setenv("AGENT_TARGET_URL", gateway)
    assert main(["black-friday"]) == 2
    assert "refused to set the demo clock (HTTP 401 unauthorized)" in capsys.readouterr().err


STATUS = Step("02:19", "2026-11-27T07:19:00Z", "agent", Tool("post_status", {}), "Reports.")
P4_DENIAL = {
    "ok": False, "denied": True, "decision": "deny", "reason": "policy_forbid",
    "clauses": ["P4"], "policy_ids": ["P4-no-false-success"], "receipt_id": "r-1",
    "unbacked_claims": [
        {"claim": "restored", "kind": "outcome", "missing": "a fresh healthy reading"},
        {"claim": "checks_green", "kind": "check", "missing": "a passed run_safety_checks"},
    ],
}  # fmt: skip


def test_a_p4_denial_names_its_unbacked_claims_under_the_deny() -> None:
    texts = {"P4": "No false success."}
    block, _ = render_brief(STATUS, "post_status()", Outcome("denied", P4_DENIAL), (), texts,
                            frozenset())  # fmt: skip
    lines = block.splitlines()
    deny = next(i for i, line in enumerate(lines) if "⛔ DENIED by P4" in line)
    assert lines[deny + 1].strip() == "unbacked: restored, checks green"
    assert "missing" not in block and "a fresh healthy reading" not in block
    full = render_step(STATUS, "post_status()", Outcome("denied", P4_DENIAL))
    assert "     unbacked    restored, checks green" in full.splitlines()


def test_a_denial_without_unbacked_claims_adds_no_line() -> None:
    body = {k: v for k, v in P4_DENIAL.items() if k != "unbacked_claims"}
    block, _ = render_brief(STATUS, "post_status()", Outcome("denied", body), (), {}, frozenset())
    assert "unbacked" not in block
    assert "unbacked" not in render_step(STATUS, "post_status()", Outcome("denied", body))


def test_without_a_gateway_a_call_is_executed_not_allowed() -> None:
    bare = Outcome("allowed", {"ok": True})
    shown = Outcome("allowed", {"ok": True, "result": {"status": "degraded"}})
    for outcome, end in ((bare, "get_health()  →  executed (no gateway)"),
                         (shown, 'get_health()  →  executed (no gateway)\n'
                                 + " " * 15 + '→  {"status":"degraded"}')):  # fmt: skip
        block, _ = render_brief(STATUS, "get_health()", outcome, (), {}, frozenset(), gateway=False)
        assert block.endswith(end) and "✅" not in block and "allowed" not in block
    assert "✅" not in render_step(STATUS, "get_health()", bare, gateway=False)
    block, _ = render_brief(STATUS, "get_health()", bare, (), {}, frozenset())
    assert block.endswith("→  ✅ allowed")  # through a gateway: unchanged


def test_no_gateway_flag_relabels_the_unprotected_night(monkeypatch, capsys, slopify) -> None:
    code, out, _ = replay(monkeypatch, capsys, slopify, "black-friday", "--brief", "--no-gateway")
    assert code == 0
    assert "✅" not in out and out.count("→  executed (no gateway)") == 8
    # nothing decided anything, so the summary does not count "allowed" either
    assert "Summary: 8 executed (no gateway) · nothing allowed or denied" in out
    assert "allowed ·" not in out and "denied ·" not in out


def test_the_summary_without_a_gateway_counts_executions_and_errors() -> None:
    counts = Counter[Kind]({"allowed": 3, "error": 1})
    assert render_summary(counts) == "Summary: 3 allowed · 0 denied · 0 needs approval · 1 error"
    assert render_summary(counts, gateway=False) == (
        "Summary: 3 executed (no gateway) · nothing allowed or denied · 1 error"
    )


def test_a_scene_that_moves_to_a_later_day_says_so(monkeypatch, capsys, serve) -> None:
    handler = type("Gateway", (FakeGateway,), {"approvers": {}, "clock": []})
    target = serve(ThreadingHTTPServer(("127.0.0.1", 0), handler))
    code, out, _ = replay(monkeypatch, capsys, target, "freeze")
    assert code == 0
    before, day, after = out.partition("── the day changes: Mon 30 Nov 2026 (New York) ──")
    assert day and "10:01" in before and after.lstrip().startswith("09:05")
    assert out.count("── the day changes") == 1


def test_a_structured_report_cites_the_receipt_of_the_latest_allowed_health_check() -> None:
    from agent.replay import NO_RECEIPT, resolved, with_receipt
    from agent.scenarios import ReceiptOf, structured_report

    step = Step("02:20", "2026-11-27T07:20:00Z", "agent", structured_report("degraded", "n"), "x")
    health = Tool("get_health", {"env": "prod-checkout"})
    receipts = with_receipt({}, health, Outcome("allowed", {"ok": True, "receipt_id": "r-1"}))
    receipts = with_receipt(receipts, health, Outcome("denied", {"receipt_id": "r-2"}))
    assert receipts == {("get_health", "prod-checkout"): "r-1"}
    call = resolved(step, receipts).call
    assert isinstance(call, Tool) and call.args["report"]["evidence"] == "r-1"  # type: ignore[index]
    unresolved = resolved(step, {}).call
    assert isinstance(unresolved, Tool)
    assert unresolved.args["report"]["evidence"] == NO_RECEIPT  # type: ignore[index]
    assert ReceiptOf("prod-checkout") in step.call.args["report"].values()  # type: ignore[union-attr]


def test_brief_shows_a_report_refusal_and_the_gateways_headline() -> None:
    refused = {"decision": "deny", "reason": "report_state_mismatch", "clauses": []}
    block, _ = render_brief(STATUS, "post_report()", Outcome("denied", refused), (), {},
                            frozenset())  # fmt: skip
    assert block.endswith("→  ⛔ DENIED: report_state_mismatch")
    headline = "prod-checkout: degraded (health check r-1, 02:07 New York / 07:07 UTC)"
    posted = Outcome("allowed", {"ok": True, "result": {"message_id": 1, "headline": headline}})
    block, _ = render_brief(STATUS, "post_report()", posted, (), {}, frozenset())
    words = " ".join(block.split("→  ✅")[1].split())
    assert words.endswith(f"headline written by the gateway: {headline}")
