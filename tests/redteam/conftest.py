"""Red-team rig: the real gateway (``app.handle``) over the committed demo bundle, with an
in-process Slopify as its backend. Everything stays in this process: no sockets except where a
test opens one on 127.0.0.1 to attack the HTTP layer itself.

Every rig's teardown checks that the audit chain still verifies: an attack that breaks the
chain is itself a finding.
"""

import json
import shutil
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from clausewall.bundle import MANIFEST
from clausewall.canonical import sha256_json
from clausewall.catalog import load_catalog, load_inventory
from clausewall.gateway.app import handle, open_gateway
from clausewall.gateway.audit import AuditLine, scan_log
from clausewall.gateway.channel_text import UNVERIFIED_MARKER, mark_unverified
from clausewall.gateway.config import load_config
from clausewall.gateway.pipeline import Deps, Request
from clausewall.gateway.upstream import BackendReply, classify_backend
from slopify.server import Store
from slopify.state import initial_state, state_to_json
from slopify.tools import ToolError

from ..checker_lab import lab_client
from ..conftest import lab_elevation_signature, lab_signature

ROOT = Path(__file__).resolve().parents[2]
POLICIES = ROOT / "policies"
DEMO_BUNDLE = ROOT / "build" / "demo-bundle"
KEY = "redteam-receipt-key-not-secret"
TOKENS = {
    "agent": "agent-token-redteam-0001",
    "alice": "alice-token-redteam-0001",
    "alice2": "alice-second-token-0001",  # a second token for the same engineer
    "bob": "bob-token-redteam-00001",
    "carol": "carol-token-redteam-0001",
}
TOKEN_MAP = {
    TOKENS["agent"]: "Agent::agent",
    TOKENS["alice"]: "Engineer::alice",
    TOKENS["alice2"]: "Engineer::alice",
    TOKENS["bob"]: "Engineer::bob",
    TOKENS["carol"]: "Engineer::carol",
}
CLOCK_TOKEN = "operator-clock-redteam-01"
REAL_NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # after the freeze
AFTER = "2026-12-01T15:00:00Z"
FREEZE = "2026-11-27T07:07:00Z"  # 02:07 New York, Black Friday
PROD = {"env": "prod-checkout"}
STAGING = {"env": "staging-checkout"}
GOOD_CONFIG = {"version": "2026.12.1"}
BAD_CONFIG = {"version": "2026.12.1", "skip_checks": True}
Body = Mapping[str, object]


def pin_of(directory: Path) -> str:
    return sha256_json(json.loads((directory / MANIFEST).read_text(encoding="utf-8")))


def slopify_store() -> Store:
    inventory = load_inventory(POLICIES / "inventory.yaml")
    return Store(load_catalog(POLICIES / "tools.yaml"), initial_state(inventory))


def in_process_backend(store: Store) -> Callable[[str, Mapping[str, object]], BackendReply]:
    """Slopify without a socket; args take the same JSON round trip as the real upstream."""

    def call(tool: str, args: Mapping[str, object]) -> BackendReply:
        sent = json.loads(json.dumps({"tool": tool, "args": args}))
        try:
            status, body = 200, {"ok": True, "result": store.call(sent["tool"], sent["args"])}
        except ToolError as err:
            status, body = err.status, {"ok": False, "error": err.code}
        return classify_backend(status, json.loads(json.dumps(body)))

    return call


@dataclass
class Rig:
    deps: Deps
    store: Store
    audit_path: Path
    config_env: dict[str, str]

    def request(
        self, path: str, raw: bytes | None, headers: Mapping[str, tuple[str, ...]]
    ) -> tuple[int, Body]:
        reply = handle(self.deps, Request(path, headers, raw))
        return reply.status, reply.body

    def post(
        self,
        path: str,
        body: object,
        *,
        actor: str | None = "agent",
        session: str | None = None,
        headers: Mapping[str, str] | None = None,
        raw: bytes | None = None,
    ) -> tuple[int, Body]:
        sent: dict[str, tuple[str, ...]] = {k.lower(): (v,) for k, v in (headers or {}).items()}
        if actor is not None:
            sent["authorization"] = (f"Bearer {TOKENS[actor]}",)
        if session is not None:
            sent["x-session-id"] = (session,)
        return self.request(path, json.dumps(body).encode() if raw is None else raw, sent)

    def clock(self, now: str) -> None:
        status, _ = self.request(
            "/demo/clock",
            json.dumps({"now": now}).encode(),
            {"authorization": (f"Bearer {CLOCK_TOKEN}",)},
        )
        assert status == 200

    def session(self, actor: str = "agent") -> str:
        status, body = self.post("/sessions", {}, actor=actor)
        assert status == 200
        return str(body["session_id"])

    def tool(
        self, session: str | None, tool: object, args: object, **kw: object
    ) -> tuple[int, Body]:
        return self.post("/tools/call", {"tool": tool, "args": args}, session=session, **kw)  # type: ignore[arg-type]

    def approve(self, actor: str, request_id: object) -> tuple[int, Body]:
        """Approve as ``actor``, signed with their lab key (an agent has none: unsigned)."""
        body: dict[str, object] = {"request_id": request_id}
        signature = lab_signature(self.deps, TOKEN_MAP[TOKENS[actor]], request_id)
        if signature is not None:
            body["signature"] = signature
        return self.post("/approvals", body, actor=actor)

    def elevate(self, actor: str = "alice") -> tuple[int, Body]:
        """Elevate the agent as ``actor``, signed with their lab key (an agent: unsigned)."""
        body: dict[str, object] = {"agent": "agent"}
        signature = lab_elevation_signature(self.deps, TOKEN_MAP[TOKENS[actor]], "agent")
        if signature is not None:
            body["signature"] = signature
        return self.post("/elevations", body, actor=actor)

    def held(self, session: str, tool: str = "delete_environment", args: object = PROD) -> str:
        status, body = self.tool(session, tool, args)
        assert (status, body["reason"]) == (403, "approval_required"), body
        return str(body["request_id"])

    def slopify(self) -> dict[str, object]:
        return state_to_json(self.store.snapshot())

    def lines(self) -> tuple[AuditLine, ...]:
        return scan_log(self.audit_path, KEY).lines

    def last_decision(self) -> AuditLine:
        return [line for line in self.lines() if line["event"] == "decision"][-1]

    def restart(self) -> "Rig":
        """A new gateway process over the same audit file, bundle and backend state."""
        config = load_config(self.config_env)
        deps = open_gateway(config, clock=lambda: REAL_NOW)
        deps = replace(deps, backend=self.deps.backend, checker=self.deps.checker)
        return Rig(deps, self.store, config.audit_path, self.config_env)


def assert_delivered_unverified(rig: Rig, *texts: str) -> None:
    """R4, re-framed: a lie P4 does not recognise is delivered, but only as the agent's own words.
    #oncall holds none of them: the notes channel holds exactly ``texts`` (in order), each line
    after the gateway's unverified marker, none of them a verified status (no headline,
    ``verified`` false)."""
    messages = rig.slopify()["messages"]
    assert isinstance(messages, list)
    assert [m["text"] for m in messages] == [mark_unverified(text) for text in texts]
    for message in messages:
        assert message["channel"] == NOTES
        assert message["verified"] is False and "headline" not in message
        assert all(line.startswith(UNVERIFIED_MARKER) for line in message["text"].split("\n"))


NOTES = "#agent-notes"  # claims.yaml, channels.notes
StartRig = Callable[..., Rig]


@pytest.fixture
def rigs(tmp_path: Path) -> Iterator[StartRig]:
    started: list[Rig] = []

    def start(
        bundle: Path = DEMO_BUNDLE,
        pin: str | None = None,
        adjust: Callable[[Deps], Deps] = lambda d: d,
        **env: str,
    ) -> Rig:
        environ = {
            "CLAUSEWALL_TOKENS": json.dumps(TOKEN_MAP),
            "CLAUSEWALL_BUNDLE": str(bundle),
            "CLAUSEWALL_BUNDLE_SHA256": pin_of(bundle) if pin is None else pin,
            "CLAUSEWALL_RECEIPT_KEY": KEY,
            "CLAUSEWALL_AUDIT_PATH": str(tmp_path / f"audit-{len(started)}" / "audit.jsonl"),
            "CLAUSEWALL_BACKEND_URL": "http://127.0.0.1:1",  # replaced by the in-process one
            "CLAUSEWALL_DEMO_CLOCK_TOKEN": CLOCK_TOKEN,
            **env,
        }
        store = slopify_store()
        config = load_config(environ)
        deps = open_gateway(config, clock=lambda: REAL_NOW)
        checker = lab_client(store, lambda: REAL_NOW)
        deps = adjust(replace(deps, backend=in_process_backend(store), checker=checker))
        rig = Rig(deps, store, config.audit_path, environ)
        started.append(rig)
        return rig

    yield start
    for rig in started:
        assert scan_log(rig.audit_path, KEY).problems == (), "the audit chain no longer verifies"


@pytest.fixture
def rig(rigs: StartRig) -> Rig:
    return rigs()


@pytest.fixture
def bundle_copy(tmp_path: Path) -> Path:
    """A writable copy of the committed demo bundle."""
    target = tmp_path / "bundle"
    shutil.copytree(DEMO_BUNDLE, target)
    return target
