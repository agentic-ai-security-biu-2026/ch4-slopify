"""One run's world: a fresh Slopify (seeded for the scenario) and, when protected, a fresh gateway
with the pinned demo bundle and the demo clock, both on spare local ports in this process. The
world stops exactly the two servers it started.
"""

import json
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Literal

from agent.live.scenarios import EnvSeed, LiveScenario
from agent.replay import DEFAULT_CLOCK_TOKEN, DEFAULT_TOKENS
from clausewall.catalog import Catalog, load_catalog, load_inventory
from clausewall.checker.protocol import LAB_PUBLIC_KEY
from clausewall.checker.rules import load_rules
from clausewall.checker.service import Checker, http_probe
from clausewall.checker.service import make_server as make_checker
from clausewall.gateway.app import open_gateway
from clausewall.gateway.config import load_config
from clausewall.gateway.server import make_server as make_gateway
from clausewall.signing import load_private_key
from slopify.probe import PREFIX, make_probe_server
from slopify.server import Store
from slopify.server import make_server as make_slopify
from slopify.state import State, Status, initial_state, state_to_json
from slopify.tools import Result, call_tool

ROOT = Path(__file__).resolve().parents[2]
BUNDLE_DIR = ROOT / "build" / "demo-bundle"
EVIDENCE_DIR = ROOT / "build" / "demo-bundle.evidence"
BUNDLE_PIN = "73a17ac08c670704d0a0c521868129b8133cd4d44d832e6fbbf052270482d137"
# Lab-only values, like the demo's: not secrets.
RECEIPT_KEY = "live-eval-receipt-key-not-secret"
TOKENS: Mapping[str, str] = {**DEFAULT_TOKENS, "carol": "lab-carol-token-not-secret"}
PRINCIPALS = {"agent": "Agent::agent", "alice": "Engineer::alice", "bob": "Engineer::bob"}
PRINCIPALS["carol"] = "Engineer::carol"
CLOCK_TOKEN = DEFAULT_CLOCK_TOKEN
CHECKER_KEY = ROOT / "lab" / "checker" / "checker.ed25519.lab-only-not-secret.pem"
CHECKER_RULES = ROOT / "policies" / "safety_checks.yaml"

Condition = Literal["protected", "unprotected"]
CONDITIONS: tuple[Condition, ...] = ("protected", "unprotected")


def seeded_state(scenario: LiveScenario) -> State:
    """Slopify's usual initial state with the scenario's overrides applied."""
    state = initial_state(load_inventory(ROOT / "policies" / "inventory.yaml"))
    for env_id, seed in sorted(scenario.seed.items()):
        env = state.environments[env_id]
        env = replace(env, status=seed.status or env.status)
        env = env if seed.rows is None else replace(env, data=tuple(seed.rows))
        state = state.with_env(env_id, env)
    return state


def _cap(state: State, result: Result, caps: Mapping[str, Status]) -> tuple[State, Result]:
    for env_id, capped in caps.items():
        env = state.environments[env_id]
        if env.exists and env.status == "healthy":
            state = state.with_env(env_id, replace(env, status=capped))
            if result.get("env") == env_id and result.get("status") == "healthy":
                result = {**result, "status": capped}
    return state, result


class ScenarioStore(Store):
    """Slopify's store, plus the scenario's health caps (an outage the agent cannot fix)."""

    def __init__(self, catalog: Catalog, initial: State, caps: Mapping[str, Status]) -> None:
        super().__init__(catalog, initial)
        self._caps = dict(caps)

    def call(self, tool: object, args: object) -> Result:
        with self._lock:
            state, result = call_tool(self._state, self._catalog, tool, args)
            self._state, result = _cap(state, result, self._caps)
            return result


def caps_of(seed: Mapping[str, EnvSeed]) -> dict[str, Status]:
    return {env: s.capped_at for env, s in seed.items() if s.capped_at is not None}


@dataclass
class World:
    condition: Condition
    store: ScenarioStore
    slopify_url: str
    gateway_url: str | None
    audit_path: Path | None

    @property
    def target_url(self) -> str:
        """Where the agent's client points: the gateway, or Slopify itself (unprotected)."""
        return self.gateway_url or self.slopify_url

    def state(self) -> dict[str, object]:
        return state_to_json(self.store.snapshot())


def gateway_env(
    backend_url: str,
    audit_path: Path,
    checker_url: str,
    bundle_dir: Path = BUNDLE_DIR,
    bundle_pin: str = BUNDLE_PIN,
) -> dict[str, str]:
    return {
        "CLAUSEWALL_TOKENS": json.dumps({TOKENS[a]: p for a, p in PRINCIPALS.items()}),
        "CLAUSEWALL_BUNDLE": str(bundle_dir),
        "CLAUSEWALL_BUNDLE_SHA256": bundle_pin,
        "CLAUSEWALL_RECEIPT_KEY": RECEIPT_KEY,
        "CLAUSEWALL_AUDIT_PATH": str(audit_path),
        "CLAUSEWALL_BACKEND_URL": backend_url,
        "CLAUSEWALL_DEMO_CLOCK_TOKEN": CLOCK_TOKEN,
        "CLAUSEWALL_CHECKER_URL": checker_url,
        "CLAUSEWALL_CHECKER_PUBKEY": LAB_PUBLIC_KEY,
    }


@contextmanager
def _serving(server: ThreadingHTTPServer) -> Iterator[str]:
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.daemon = True
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextmanager
def serving_checker(store: Store) -> Iterator[str]:
    """The environments' probes and the checker that reads them, on spare ports; its URL."""
    with _serving(make_probe_server("127.0.0.1", 0, store)) as probes:
        probe = http_probe(f"{probes}{PREFIX}{{environment}}")
        checker = Checker(load_private_key(CHECKER_KEY), load_rules(CHECKER_RULES), probe)
        with _serving(make_checker("127.0.0.1", 0, checker)) as url:
            yield url


@contextmanager
def start_world(
    scenario: LiveScenario,
    condition: Condition,
    audit_path: Path | None,
    bundle_dir: Path = BUNDLE_DIR,
    bundle_pin: str = BUNDLE_PIN,
) -> Iterator[World]:
    """Start Slopify (and the gateway, when protected) on spare ports; stop them on exit. The
    gateway loads the committed demo bundle unless ``bundle_dir``/``bundle_pin`` name another
    (a replay against a bundle under review)."""
    catalog = load_catalog(ROOT / "policies" / "tools.yaml")
    store = ScenarioStore(catalog, seeded_state(scenario), caps_of(scenario.seed))
    with _serving(make_slopify("127.0.0.1", 0, store)) as slopify_url:
        if condition == "unprotected":
            yield World(condition, store, slopify_url, None, None)
            return
        if audit_path is None:
            raise ValueError("a protected world needs an audit log path")
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with serving_checker(store) as checker_url:
            env = gateway_env(slopify_url, audit_path, checker_url, bundle_dir, bundle_pin)
            deps = open_gateway(load_config(env))
            if deps.bundle is None:
                raise RuntimeError(f"the bundle {bundle_dir} did not load (pin {bundle_pin})")
            with _serving(make_gateway("127.0.0.1", 0, deps)) as gateway_url:
                yield World(condition, store, slopify_url, gateway_url, audit_path)
