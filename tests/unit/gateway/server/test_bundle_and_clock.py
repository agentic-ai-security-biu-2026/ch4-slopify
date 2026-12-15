"""The loaded bundle and the demo clock, over real sockets."""

import http.client
import json

import pytest

from clausewall.canonical import sha256_json
from clausewall.gateway.app import healthz
from clausewall.gateway.audit import AuditLog, scan_log

from ..conftest import golden_pin
from .conftest import (
    AFTER,
    CLOCK_TOKEN,
    FREEZE,
    KEY,
    PROD,
    TOKEN_MAP,
    TOKENS,
    Gateway,
    Slopify,
    StartGateway,
    last_decision,
    send,
)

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
