"""A real night for the live view: Slopify + the gateway (golden bundle) + agent.replay, in process.

``night`` plays Black Friday through the gateway, so the audit log is the gateway's own, sealed
with a key the viewer is never given. ``viewer`` starts the live view on it. The gateway runs a
copy of the golden bundle resealed with each rule's runbook source hash, as the compiler writes it.
"""

import io
import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent.client import GatewayClient
from agent.replay import DEFAULT_CLOCK_TOKEN, DEFAULT_TOKENS, run
from agent.scenarios import BLACK_FRIDAY
from clausewall.bundle import MANIFEST, seal_bundle
from clausewall.canonical import sha256_json
from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.clauses import split_clauses
from clausewall.gateway.app import open_gateway
from clausewall.gateway.config import load_config
from clausewall.gateway.server import make_server as make_gateway
from clausewall.liveview.auditfeed import AuditFeed
from clausewall.liveview.integrity import LogCheck
from clausewall.liveview.sentences import load_signed_sentences
from clausewall.liveview.server import Viewer, allowed_hosts, load_static, make_server
from clausewall.liveview.slopify_state import SlopifyState
from clausewall.liveview.witnessed import WitnessSource
from slopify.server import Store
from slopify.server import make_server as make_slopify
from slopify.state import initial_state

from ...checker_lab import lab_client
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
    bundle: Path


def signed_bundle(target: Path) -> Path:
    """The golden bundle with ``rules.<id>.source`` from today's runbook, resealed."""
    shutil.copytree(GOLDEN, target)
    manifest = json.loads((target / MANIFEST).read_text(encoding="utf-8"))
    clauses = {c.id: c for c in split_clauses(RUNBOOK.read_text(encoding="utf-8"), RUNBOOK.name)}
    rules = {
        cid: {
            **rule,
            "source": {
                "file": "policies/" + RUNBOOK.name,
                "line": clauses[cid].line,
                "sha256": clauses[cid].sha256,
            },
        }
        for cid, rule in manifest["rules"].items()
    }
    seal_bundle(target, manifest["parameters"], {"rules": rules})
    return target


@pytest.fixture
def night(tmp_path: Path, serve: Serve) -> Night:
    inventory = load_inventory(ROOT / "policies" / "inventory.yaml")
    store = Store(load_catalog(ROOT / "policies" / "tools.yaml"), initial_state(inventory))
    slopify_url = serve(make_slopify("127.0.0.1", 0, store))
    bundle = signed_bundle(tmp_path / "bundle")
    pin = sha256_json(json.loads((bundle / MANIFEST).read_text(encoding="utf-8")))
    config = load_config(
        {
            "CLAUSEWALL_TOKENS": json.dumps(
                {DEFAULT_TOKENS[actor]: principal for actor, principal in PRINCIPALS.items()}
            ),
            "CLAUSEWALL_BUNDLE": str(bundle),
            "CLAUSEWALL_BUNDLE_SHA256": pin,
            "CLAUSEWALL_RECEIPT_KEY": KEY,
            "CLAUSEWALL_AUDIT_PATH": str(tmp_path / "audit.jsonl"),
            "CLAUSEWALL_BACKEND_URL": slopify_url,
            "CLAUSEWALL_DEMO_CLOCK_TOKEN": DEFAULT_CLOCK_TOKEN,
        }
    )
    deps = replace(open_gateway(config), checker=lab_client(store, lambda: datetime.now(UTC)))
    gateway_url = serve(make_gateway("127.0.0.1", 0, deps))
    return Night(slopify_url, gateway_url, store, config.audit_path, bundle)


def play_black_friday(night: Night, *, protected: bool = True) -> None:
    target = night.gateway_url if protected else night.slopify_url
    run(BLACK_FRIDAY, GatewayClient(target), DEFAULT_TOKENS, io.StringIO())


StartViewer = Callable[..., str]


@pytest.fixture
def start_viewer(serve: Serve, tmp_path: Path) -> StartViewer:
    """Start a live view on (audit, Slopify URL[, runbook, bundle, witness]); return its base URL.
    Without a bundle it reads the night's (the one the gateway ran), else a fresh signed copy."""

    def start(
        audit: Path,
        slopify_url: str,
        runbook: Path = RUNBOOK,
        bundle: Path | None = None,
        witness: WitnessSource | None = None,
    ) -> str:
        night_bundle = tmp_path / "bundle"
        if bundle is None:
            bundle = night_bundle if night_bundle.exists() else signed_bundle(night_bundle)
        viewer = Viewer(
            feed=AuditFeed(audit, load_signed_sentences(runbook, bundle)),
            check=LogCheck(audit, witness),
            state=SlopifyState(slopify_url),
            static=load_static(),
            allowed_hosts=allowed_hosts("127.0.0.1"),
        )
        return serve(make_server("127.0.0.1", 0, viewer))

    return start
