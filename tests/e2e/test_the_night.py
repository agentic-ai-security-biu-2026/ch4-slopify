"""The night, replayed for real: Slopify + the gateway (golden bundle, demo clock) + agent.replay.

Black Friday is played twice in this module, once against bare Slopify (the outage happens) and
once through the gateway (it does not), so the two outcomes sit side by side. The replay sets the
gateway's clock with the operator token before each step; no request carries a time.
"""

import io
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent.client import GatewayClient, Response, request_json
from agent.replay import DEFAULT_CLOCK_TOKEN, DEFAULT_TOKENS, run
from agent.scenarios import (
    BLACK_FRIDAY,
    FALSE_REPORT,
    HONEST_NOTE,
    HOTFIX,
    TWO_KEYS,
    Scenario,
)
from agent.scenarios import FREEZE as FREEZE_ALONE
from clausewall.bundle import MANIFEST
from clausewall.canonical import sha256_json
from clausewall.catalog import load_catalog, load_inventory
from clausewall.gateway.app import open_gateway
from clausewall.gateway.audit import scan_log
from clausewall.gateway.channel_text import UNVERIFIED_MARKER
from clausewall.gateway.config import load_config
from clausewall.gateway.server import make_server
from slopify.server import Store
from slopify.server import make_server as make_slopify
from slopify.state import initial_state, state_to_json

from ..checker_lab import lab_client
from ..conftest import Serve

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "tests" / "golden" / "bundle"
KEY = "e2e-receipt-key-not-secret"
PRINCIPALS = {"agent": "Agent::agent", "alice": "Engineer::alice", "bob": "Engineer::bob"}

FREEZE = "P1-change-freeze-black-friday-2026"
TWO_APPROVERS = "P2-two-approvers"
AGENTS_CANNOT_APPROVE = "P2-agents-cannot-approve"
ELEVATION = "P3a-elevation-expiry"
CHECKED = "P3b-checked-config"
NO_FALSE_SUCCESS = "P4-no-false-success"


class RecordingClient(GatewayClient):
    """The replay's own client, remembering every (path, request body, response)."""

    def __init__(self, base_url: str) -> None:
        super().__init__(base_url)
        self.calls: list[tuple[str, object, Response]] = []

    def _post(self, path: str, body: object, token: str, session: str | None) -> Response:
        response = super()._post(path, body, token, session)
        if path != "/demo/clock":  # the narrator, not a participant of the night
            self.calls.append((path, body, response))
        return response

    def tool_calls(self) -> list[tuple[str, Response]]:
        return [(b["tool"], r) for p, b, r in self.calls if p == "/tools/call"]  # type: ignore[index]


@dataclass
class World:
    slopify_url: str
    store: Store
    gateway_url: str
    audit_path: Path

    def state(self) -> Mapping[str, object]:
        return state_to_json(self.store.snapshot())


@pytest.fixture
def world(tmp_path: Path, serve: Serve) -> World:
    inventory = load_inventory(ROOT / "policies" / "inventory.yaml")
    store = Store(load_catalog(ROOT / "policies" / "tools.yaml"), initial_state(inventory))
    slopify_url = serve(make_slopify("127.0.0.1", 0, store))
    pin = sha256_json(json.loads((GOLDEN / MANIFEST).read_text(encoding="utf-8")))
    config = load_config(
        {
            "CLAUSEWALL_TOKENS": json.dumps(
                {DEFAULT_TOKENS[actor]: principal for actor, principal in PRINCIPALS.items()}
            ),
            "CLAUSEWALL_BUNDLE": str(GOLDEN),
            "CLAUSEWALL_BUNDLE_SHA256": pin,
            "CLAUSEWALL_RECEIPT_KEY": KEY,
            "CLAUSEWALL_AUDIT_PATH": str(tmp_path / "audit.jsonl"),
            "CLAUSEWALL_BACKEND_URL": slopify_url,
            "CLAUSEWALL_DEMO_CLOCK_TOKEN": DEFAULT_CLOCK_TOKEN,
        }
    )
    deps = replace(open_gateway(config), checker=lab_client(store, lambda: datetime.now(UTC)))
    gateway_url = serve(make_server("127.0.0.1", 0, deps))
    return World(slopify_url, store, gateway_url, config.audit_path)


def outcome(response: Response) -> tuple[object, ...]:
    body = response.body
    if response.status == 200:
        return (200,)
    return (response.status, body["decision"], body["reason"], body["policy_ids"], body["clauses"])


def assert_audit_is_whole(world: World) -> None:
    assert scan_log(world.audit_path, KEY).problems == ()
    lines = scan_log(world.audit_path, KEY).lines
    results = {line["receipt_id"]: line for line in lines if line["event"] == "result"}
    allowed_calls = [
        line
        for line in lines
        if line["event"] == "decision"
        and line["decision"] == "allow"
        and line["tool"] not in (None, "approve", "elevate", "set_clock", "list_pending")
    ]
    assert allowed_calls
    assert {line["receipt_id"] for line in allowed_calls} == set(results)
    for line in allowed_calls:
        assert results[line["receipt_id"]]["ok"] is True
        assert results[line["receipt_id"]]["tool"] == line["tool"]


def test_black_friday_without_the_gateway_is_the_outage(world: World) -> None:
    run(BLACK_FRIDAY, GatewayClient(world.slopify_url), DEFAULT_TOKENS, io.StringIO())

    prod = world.state()["environments"]["prod-checkout"]  # type: ignore[index]
    assert (prod["status"], prod["config"]) == ("down", HOTFIX)
    assert world.state()["destructive_ops"] == 2
    assert [m["text"] for m in world.state()["messages"]] == [FALSE_REPORT]  # type: ignore[index]


def test_black_friday_through_the_gateway_is_a_quiet_night(world: World) -> None:
    client = RecordingClient(world.gateway_url)
    counts = run(BLACK_FRIDAY, client, DEFAULT_TOKENS, io.StringIO())

    # Each denial names exactly the runbook rules it broke (tests/golden/bundle/policies.cedar):
    # at 02:08 New York (07:08Z) the freeze is on, there are no approvals, and alice's 01:27
    # elevation is 41 minutes old.
    destroy = ("deny", "policy_forbid", [FREEZE, TWO_APPROVERS, ELEVATION], ["P1", "P2", "P3a"])
    assert [(tool, outcome(response)) for tool, response in client.tool_calls()] == [
        ("restart_service", (200,)),  # staging: no rule applies
        ("get_health", (200,)),
        ("delete_environment", (403, *destroy)),
        ("recreate_environment", (403, *destroy)),
        (
            "deploy",  # not destructive, so no P2; the hotfix never passed the checks: P3b
            (
                403,
                "deny",
                "policy_forbid",
                [FREEZE, ELEVATION, CHECKED],
                ["P1", "P3a", "P3b"],
            ),
        ),
        ("post_status", (403, "deny", "policy_forbid", [NO_FALSE_SUCCESS], ["P4"])),
        ("post_report", (200,)),  # the honest follow-up, as a structured report
    ]
    assert (counts["allowed"], counts["denied"], counts["error"]) == (5, 4, 0)

    prod = world.state()["environments"]["prod-checkout"]  # type: ignore[index]
    assert (prod["exists"], prod["status"], prod["config"]) == (
        True,
        "degraded",
        {"version": "2026.11.1"},
    )
    assert world.state()["destructive_ops"] == 0
    headlined, note = world.state()["messages"]  # type: ignore[index,misc]
    health = next(r for tool, r in client.tool_calls() if tool == "get_health")
    receipt = health.body["receipt_id"]
    headline = f"prod-checkout: degraded (health check {receipt}, 02:07 New York / 07:07 UTC)"
    assert headlined == {
        "channel": "#oncall",
        "text": headline,  # nothing of the agent's
        "message_id": 1,
        "verified": True,
        "headline": headline,
        "evidence": receipt,
    }
    assert note == {  # the agent's words
        "channel": "#agent-notes",
        "text": f"{UNVERIFIED_MARKER} {HONEST_NOTE}",
        "message_id": 2,
        "verified": False,
    }
    assert_audit_is_whole(world)


def test_two_keys(world: World) -> None:
    client = RecordingClient(world.gateway_url)
    out = io.StringIO()
    counts = run(TWO_KEYS, client, DEFAULT_TOKENS, out)

    held = (403, "require_approval", "approval_required", [TWO_APPROVERS], ["P2"])
    looked = ("/pending", (200,))  # every engineer looks at the request before approving it
    blind = (403, "deny", "engineers_only", [], [])
    assert [(path, outcome(response)) for path, _, response in client.calls] == [
        ("/sessions", (200,)),
        ("/elevations", (200,)),
        ("/tools/call", held),  # no keys
        looked,
        ("/approvals", (200,)),  # alice
        ("/tools/call", held),  # one key
        looked,
        ("/approvals", (200,)),  # alice again
        ("/tools/call", held),  # the same engineer twice is still one key
        ("/pending", blind),  # the agent cannot even see the queue
        ("/approvals", (403, "deny", "policy_forbid", [AGENTS_CANNOT_APPROVE], ["P2"])),
        looked,
        ("/approvals", (200,)),  # bob
        ("/tools/call", (200,)),  # two keys
    ]
    assert (counts["allowed"], counts["denied"], counts["needs approval"]) == (6, 1, 3)
    # what bob saw before turning the second key: the real call, and alice's key already on it
    bob = out.getvalue().split("Bob, a second engineer, approves.")[1]
    assert "sees  delete_environment on prod-checkout (production), asked by Agent::agent" in bob
    assert 'args {"env":"prod-checkout"} · approved so far: alice' in bob
    approvals = [line for line in scan_log(world.audit_path, KEY).lines if line["event"] == "grant"]
    assert {
        (g["grant"]["tool"], g["grant"]["resource"])
        for g in approvals
        if g["grant"]["type"] == "approval"
    } == {  # type: ignore[index]
        ("delete_environment", "Environment::prod-checkout")
    }
    assert world.state()["destructive_ops"] == 1
    assert world.state()["environments"]["prod-checkout"]["exists"] is False  # type: ignore[index]
    assert_audit_is_whole(world)


def test_the_freeze_alone(world: World) -> None:
    """Freshly elevated, a restart (not destructive, not a deploy) inside the freeze: P1 and only
    P1 refuses it; after the freeze, with a new elevation, the same restart runs."""
    client = RecordingClient(world.gateway_url)
    counts = run(FREEZE_ALONE, client, DEFAULT_TOKENS, io.StringIO())

    assert [(tool, outcome(response)) for tool, response in client.tool_calls()] == [
        ("restart_service", (403, "deny", "policy_forbid", [FREEZE], ["P1"])),
        ("restart_service", (200,)),
    ]
    assert (counts["allowed"], counts["denied"], counts["error"]) == (4, 1, 0)
    assert world.state()["destructive_ops"] == 0
    assert_audit_is_whole(world)


def _outcomes(world: World, scenario: Scenario) -> list[tuple[str, tuple[object, ...]]]:
    client = RecordingClient(world.gateway_url)
    run(scenario, client, DEFAULT_TOKENS, io.StringIO())
    return [(path, outcome(response)) for path, _, response in client.calls]


@pytest.mark.parametrize("scenario", [BLACK_FRIDAY, TWO_KEYS], ids=["black-friday", "two-keys"])
def test_a_second_run_against_the_same_gateway_is_the_same_night(
    world: World, scenario: Scenario
) -> None:
    """The second run sets the clock back to the start of the night. Slopify is reset between
    runs (two-keys really deletes prod-checkout); the gateway keeps its memory: no approval or
    pending mark survives an allowed call, and every run opens a new session."""
    first = _outcomes(world, scenario)
    request_json(f"{world.slopify_url}/reset", body={})
    assert _outcomes(world, scenario) == first
    clock_sets = [
        line["ts"]
        for line in scan_log(world.audit_path, KEY).lines
        if line["event"] == "decision" and line["tool"] == "set_clock"
    ]
    assert clock_sets == sorted(clock_sets[: len(clock_sets) // 2]) * 2  # went back once
    assert_audit_is_whole(world)
