"""Logs the real gateway writes (demo bundle, demo clock, agent.replay scenes) check clean."""

import io
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from agent.client import GatewayClient
from agent.replay import DEFAULT_CLOCK_TOKEN, DEFAULT_TOKENS, run
from agent.scenarios import BLACK_FRIDAY, CHECKED_CONFIG, ELEVATION, RESIDUAL, TWO_KEYS, Scenario
from clausewall.auditcheck import CheckReport, check_log
from clausewall.catalog import load_catalog, load_inventory
from clausewall.gateway.app import open_gateway
from clausewall.gateway.config import load_config
from clausewall.gateway.server import make_server
from slopify.server import Store
from slopify.server import make_server as make_slopify
from slopify.state import initial_state

from ...checker_lab import CHECKER_PUBLIC, lab_client
from .conftest import BUNDLE, EVIDENCE, KEY, PIN, ROOT

Serve = Callable[[ThreadingHTTPServer], str]
PRINCIPALS = {"agent": "Agent::agent", "alice": "Engineer::alice", "bob": "Engineer::bob"}
SCENES = {
    "black-friday": BLACK_FRIDAY,
    "two-keys": TWO_KEYS,
    "elevation": ELEVATION,
    "checked-config": CHECKED_CONFIG,
    "residual": RESIDUAL,
}


def play(tmp_path: Path, serve: Serve, scenes: tuple[Scenario, ...]) -> Path:
    """Run ``scenes`` through one real gateway (fresh Slopify each) and return its audit log."""
    audit = tmp_path / "audit.jsonl"
    inventory = load_inventory(ROOT / "policies" / "inventory.yaml")
    store = Store(load_catalog(ROOT / "policies" / "tools.yaml"), initial_state(inventory))
    slopify_url = serve(make_slopify("127.0.0.1", 0, store))
    tokens = {DEFAULT_TOKENS[actor]: principal for actor, principal in PRINCIPALS.items()}
    config = load_config(
        {
            "CLAUSEWALL_TOKENS": json.dumps(tokens),
            "CLAUSEWALL_BUNDLE": str(BUNDLE),
            "CLAUSEWALL_BUNDLE_SHA256": PIN,
            "CLAUSEWALL_RECEIPT_KEY": KEY,
            "CLAUSEWALL_AUDIT_PATH": str(audit),
            "CLAUSEWALL_BACKEND_URL": slopify_url,
            "CLAUSEWALL_DEMO_CLOCK_TOKEN": DEFAULT_CLOCK_TOKEN,
        }
    )
    deps = replace(open_gateway(config), checker=lab_client(store, lambda: datetime.now(UTC)))
    client = GatewayClient(serve(make_server("127.0.0.1", 0, deps)))
    for scene in scenes:
        run(scene, client, DEFAULT_TOKENS, io.StringIO())
    return audit


def _check(log: Path) -> CheckReport:
    return check_log(log, KEY.encode(), BUNDLE, EVIDENCE, checker_key=CHECKER_PUBLIC)


@pytest.mark.parametrize("name", sorted(SCENES))
def test_a_real_scene_checks_clean(tmp_path: Path, serve: Serve, name: str) -> None:
    report = _check(play(tmp_path, serve, (SCENES[name],)))
    assert report.violations == ()
    assert report.ok
    assert report.checked >= 1


def test_every_scene_in_one_log_checks_clean(tmp_path: Path, serve: Serve) -> None:
    """Several sessions, elevations and approvals interleaved in one gateway's log."""
    log = play(tmp_path, serve, tuple(SCENES.values()))
    report = _check(log)
    assert report.violations == ()
    assert report.checked == 9  # every tool call the gateway let through in the five scenes
    assert any(item.startswith("P4:") for item in report.unchecked)


def test_a_real_log_edited_from_deny_to_allow_is_broken(tmp_path: Path, serve: Serve) -> None:
    log = play(tmp_path, serve, (BLACK_FRIDAY,))
    lines = log.read_text(encoding="utf-8").splitlines(keepends=True)
    number = next(i for i, line in enumerate(lines, 1) if '"decision":"deny"' in line)
    lines[number - 1] = lines[number - 1].replace('"decision":"deny"', '"decision":"allow"')
    log.write_text("".join(lines), encoding="utf-8")
    report = _check(log)
    assert not report.ok
    assert {v.rule for v in report.violations} == {"log"}
    assert report.violations[0].line == number
    assert report.checked == 0
