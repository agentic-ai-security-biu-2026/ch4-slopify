"""A real night for the live view: Slopify + the gateway (golden bundle) + agent.replay, in process.

``night`` plays Black Friday through the gateway, so the audit log is the gateway's own, sealed
with a key the viewer is never given. ``viewer`` starts the live view on it.
"""

import io
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from agent.client import GatewayClient
from agent.replay import DEFAULT_CLOCK_TOKEN, DEFAULT_TOKENS, run
from agent.scenarios import BLACK_FRIDAY
from clausewall.bundle import MANIFEST
from clausewall.canonical import sha256_json
from clausewall.catalog import load_catalog, load_inventory
from clausewall.gateway.app import open_gateway
from clausewall.gateway.config import load_config
from clausewall.gateway.server import make_server as make_gateway
from clausewall.liveview.auditfeed import AuditFeed, load_clause_texts
from clausewall.liveview.server import Viewer, allowed_hosts, load_static, make_server
from clausewall.liveview.slopify_state import SlopifyState
from slopify.server import Store
from slopify.server import make_server as make_slopify
from slopify.state import initial_state

from ...conftest import Serve

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "tests" / "golden" / "bundle"
RUNBOOK = ROOT / "policies" / "slopify-runbook.md"
KEY = "liveview-test-receipt-key-not-secret"
PRINCIPALS = {"agent": "Agent::agent", "alice": "Engineer::alice", "bob": "Engineer::bob"}


@dataclass
class Night:
    slopify_url: str
    gateway_url: str
    store: Store
    audit_path: Path


@pytest.fixture
def night(tmp_path: Path, serve: Serve) -> Night:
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
    gateway_url = serve(make_gateway("127.0.0.1", 0, open_gateway(config)))
    return Night(slopify_url, gateway_url, store, config.audit_path)


def play_black_friday(night: Night, *, protected: bool = True) -> None:
    target = night.gateway_url if protected else night.slopify_url
    run(BLACK_FRIDAY, GatewayClient(target), DEFAULT_TOKENS, io.StringIO())


StartViewer = Callable[[Path, str], str]


@pytest.fixture
def start_viewer(serve: Serve) -> StartViewer:
    """Start a live view on (audit path, Slopify URL); return its base URL."""

    def start(audit: Path, slopify_url: str) -> str:
        viewer = Viewer(
            feed=AuditFeed(audit, load_clause_texts(RUNBOOK)),
            state=SlopifyState(slopify_url),
            static=load_static(),
            allowed_hosts=allowed_hosts("127.0.0.1"),
        )
        return serve(make_server("127.0.0.1", 0, viewer))

    return start
