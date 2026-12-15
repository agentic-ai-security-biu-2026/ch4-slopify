"""A writer of synthetic gateway histories: valid as logs, sealed with the project's own writer.

``History`` writes lines through ``clausewall.gateway.audit.AuditLog`` (the gateway's writer), so
each synthetic log is correctly chained and signed with the test key. What the lines *describe*
is up to the test: a well-behaved gateway or one that let something through it should not have.
"""

import json
import secrets
from pathlib import Path

import pytest

from clausewall.auditcheck import CheckReport, check_log
from clausewall.canonical import sha256_json
from clausewall.checker.protocol import (
    HealthResult,
    Probed,
    SafetyResult,
    nonce_for,
    signed_record,
)
from clausewall.gateway.audit import AuditLog
from clausewall.signing import (
    approval_payload,
    elevation_payload,
    lab_key_path,
    load_private_key,
    sign,
)

from ...checker_lab import CHECKER_KEY, CHECKER_PUBLIC

ROOT = Path(__file__).resolve().parents[3]
BUNDLE = ROOT / "build" / "demo-bundle"
EVIDENCE = ROOT / "build" / "demo-bundle.evidence"
KEY = "auditcheck-test-key-not-secret"
PIN = sha256_json(json.loads((BUNDLE / "manifest.json").read_text(encoding="utf-8")))
AGENT = "Agent::agent"
ALICE, BOB, CAROL = "Engineer::alice", "Engineer::bob", "Engineer::carol"
PROD = "prod-checkout"
STAGING = "staging-checkout"
TEXT_TO_NOTES = {"text": "#agent-notes", "verified_channels_take": "post_report"}
CALM = "2026-12-01T14:00:00Z"  # outside the freeze
FREEZE = "2026-11-27T07:08:00Z"  # inside black-friday-2026
PLATFORM_TOOLS = frozenset({"list_environments", "run_safety_checks", "post_status"})


def lab_grant_signature(
    grant: dict[str, object], requester: str, bundle_sha256: str = PIN, nonce: str | None = None
) -> dict[str, object] | None:
    """The signature a current gateway records in an approval grant line: the approver's lab key
    over the call the line names, the hold's nonce and the bundle, signed when it counts
    (``issued_at``). None for an approver with no lab key (an agent)."""
    path = lab_key_path(str(grant["approver"]))
    if not path.exists():
        return None
    evaluated = grant.get("evaluated_as")
    nonce = secrets.token_hex(16) if nonce is None else nonce
    payload = approval_payload(
        request_id=str(grant["request_id"]),
        approver=str(grant["approver"]),
        requester=requester,
        tool=str(grant["tool"]),
        resource=str(grant["resource"]),
        args_sha256=str(grant.get("args_sha256")),
        evaluated_as=evaluated if isinstance(evaluated, str) else None,
        nonce=nonce,
        bundle_sha256=bundle_sha256,
        signed_at=str(grant["issued_at"]),
    )
    record = sign(load_private_key(path), payload)
    signed = {"signed_at": grant["issued_at"], "requester": requester, "nonce": nonce}
    return {**record, **signed, "lab": True}


def lab_elevation_signature(
    grant: dict[str, object], by: str, bundle_sha256: str = PIN
) -> dict[str, object] | None:
    """The signature a current gateway records in an elevation grant line: the engineer's lab
    key over the agent, its session and the bundle, signed when it counts (``granted_at``).
    None for a principal with no lab key (an agent)."""
    kind, _, engineer = by.partition("::")
    path = lab_key_path(engineer)
    if kind != "Engineer" or not path.exists():
        return None
    payload = elevation_payload(
        agent=str(grant["agent"]),
        session_id=str(grant["session_id"]),
        engineer=engineer,
        bundle_sha256=bundle_sha256,
        signed_at=str(grant["granted_at"]),
    )
    record = sign(load_private_key(path), payload)
    return {**record, "signed_at": grant["granted_at"], "lab": True}


def attestation(
    receipt: str, result: SafetyResult | HealthResult, at: str, key: object = CHECKER_KEY
) -> dict[str, object]:
    """A result line's ``checker`` field with the checker's signed record for ``receipt``."""
    record = json.loads(signed_record(key, result, nonce_for(receipt), at))  # type: ignore[arg-type]
    said: object = (
        result.result
        if isinstance(result, SafetyResult)
        else {env: seen.status for env, seen in result.readings.items()}
    )
    return {"record": record, "problem": None, "backend_said": said}


class History:
    """Appends one event at a time; every method returns the 1-based line it wrote."""

    def __init__(self, path: Path, *, bundle_sha256: str = PIN) -> None:
        self.path = path
        self.log = AuditLog(path, KEY)
        self.bundle_sha256 = bundle_sha256
        self.ts = CALM
        self.sessions: dict[str, str] = {}
        self.receipts: dict[int, str] = {}  # decision line -> receipt id
        # held request id -> the grant keys a current gateway writes for it (args hash, and what
        # a SQL call is evaluated as)
        self.held_shown: dict[str, dict[str, object]] = {}
        self.requesters: dict[str, str] = {}  # held request id -> who asked

    def _append(self, event: str, **fields: object) -> int:
        blank = dict.fromkeys(
            (
                "receipt_id",
                "session_id",
                "principal",
                "tool",
                "args_sha256",
                "resource",
                "decision",
                "policy_ids",
                "clauses",
                "reason",
            )
        )
        line = self.log.append(
            {
                **blank,
                "event": event,
                "ts": self.ts,
                "clock": "simulated",
                "bundle_sha256": self.bundle_sha256,
                **fields,
            }
        )
        return int(str(line["seq"])) + 1

    def at(self, ts: str) -> "History":
        self.ts = ts
        return self

    def start(self, ok: bool = True) -> int:
        self.sessions = {}  # a gateway start forgets every session (section 3)
        return self._append("bundle", ok=ok, reason=None if ok else "bundle_invalid")

    def _decision(self, principal: str, tool: str | None, **fields: object) -> tuple[int, str]:
        receipt = "r-" + secrets.token_hex(8)
        decision = fields.pop("decision", "allow")
        number = self._append(
            "decision",
            receipt_id=receipt,
            principal=principal,
            tool=tool,
            decision=decision,
            reason=None if decision == "allow" else "policy_forbid",
            policy_ids=[],
            clauses=["baseline"] if decision == "allow" else [],
            request_id=fields.pop("request_id", None),
            **fields,
        )
        self.receipts[number] = receipt
        return number, receipt

    def session(self, principal: str = AGENT) -> int:
        _, receipt = self._decision(principal, None)
        new = "s-" + secrets.token_hex(16)
        number = self._append(
            "session",
            receipt_id=receipt,
            principal=principal,
            session_id=new,
            ended_session_id=self.sessions.get(principal),
        )
        self.sessions[principal] = new
        return number

    def elevate(self, by: str = ALICE, agent: str = "agent", *, session: str | None = None) -> int:
        _, receipt = self._decision(by, "elevate", resource="Platform::slopify")
        grant = {
            "type": "elevation",
            "agent": agent,
            "session_id": session or self.sessions[f"Agent::{agent}"],
            "granted_at": self.ts,
        }
        signature = lab_elevation_signature(grant, by, self.bundle_sha256)
        if signature is not None:
            grant = {**grant, "signature": signature}
        return self._append("grant", receipt_id=receipt, principal=by, tool="elevate", grant=grant)

    def approve(
        self,
        by: str,
        request_id: str,
        tool: str,
        env: str,
        issued_at: str = "",
        older_shape: bool = False,
        **shown: object,
    ) -> int:
        """An approval grant line; ``shown`` sets the newer grant keys (``args_sha256``,
        ``evaluated_as``, ``evaluated_because``). Without them, the ones a current gateway writes
        for the held call; with ``older_shape``, none (a line of the older shape)."""
        if not shown and not older_shape:
            shown = self.held_shown.get(request_id, {})
        _, receipt = self._decision(by, "approve", resource="Platform::slopify")
        grant = {
            "type": "approval",
            "request_id": request_id,
            "approver": by.rpartition("::")[2],
            "issued_at": issued_at or self.ts,
            "tool": tool,
            "resource": f"Environment::{env}",
            **shown,
        }
        requester = self.requesters.get(request_id, AGENT)
        signature = lab_grant_signature(grant, requester, self.bundle_sha256)
        if signature is not None:
            grant = {**grant, "signature": signature}
        return self._append("grant", receipt_id=receipt, principal=by, tool="approve", grant=grant)

    def call(
        self,
        tool: str,
        env: str | None = None,
        *,
        principal: str = AGENT,
        decision: str = "allow",
        request_id: str | None = None,
        result: bool = True,
        args: object = None,
        evaluated_as: str | None = None,
        evaluated_because: str | None = None,
        delivered_to: object = None,
        health: str = "healthy",
        checker: object = None,
        report: object = None,
    ) -> int:
        """A tool call decision (and its result line when allowed and ``result``); a SQL call
        the gateway evaluated as another tool names it in ``evaluated_as``. A config check passes
        and an environment is in ``health``, signed by the checker, unless ``checker`` says what the
        result line carries instead (``{}``: nothing)."""
        resource = "Platform::slopify" if env is None else f"Environment::{env}"
        args = args if args is not None else ({"env": env} if env else {})
        identity = {
            "principal": principal,
            "session_id": self.sessions.get(principal),
            "tool": tool,
            "args_sha256": sha256_json(args),
            "resource": resource,
        }
        rid = request_id or sha256_json({"principal": principal, "tool": tool, "args": args})[:32]
        if decision == "require_approval":
            self.requesters[rid] = principal
            because = {} if evaluated_because is None else {"evaluated_because": evaluated_because}
            evaluated = {} if evaluated_as is None else {"evaluated_as": evaluated_as, **because}
            self.held_shown[rid] = {"args_sha256": sha256_json(args), **evaluated}
        given = args.get("config") if isinstance(args, dict) else None
        config = None if given is None else sha256_json(given)
        number, receipt = self._decision(
            principal,
            tool,
            decision=decision,
            request_id=rid,
            **{k: v for k, v in identity.items() if k not in ("principal", "tool")},
            **({} if evaluated_as is None else {"evaluated_as": evaluated_as}),
            **({} if evaluated_because is None else {"evaluated_because": evaluated_because}),
            **({} if delivered_to is None else {"delivered_to": delivered_to}),
            **({} if report is None else {"report": report}),
            **({} if config is None else {"config_sha256": config}),
        )
        if decision == "allow" and result:
            if checker is None:
                checker = self._signed(receipt, tool, env, config, health)
            self.result(receipt, identity, **({"checker": checker} if checker else {}))
        return number

    def _signed(
        self, receipt: str, tool: str, env: str | None, config: str | None, health: str
    ) -> dict[str, object]:
        if tool == "run_safety_checks" and config is not None:
            return attestation(receipt, SafetyResult(config, (), "0" * 64), self.ts)
        if env is not None and (tool == "get_health" or config is not None):
            return attestation(receipt, HealthResult({env: Probed(health, config)}), self.ts)
        return {}

    def result(
        self, receipt: str, identity: dict[str, object], ok: bool = True, **more: object
    ) -> int:
        return self._append(
            "result",
            receipt_id=receipt,
            ok=ok,
            result_sha256=sha256_json({"ok": ok}),
            error=None,
            **identity,
            **more,
        )

    def request_id(self, tool: str, env: str, principal: str = AGENT, args: object = None) -> str:
        args = args if args is not None else {"env": env}
        return sha256_json({"principal": principal, "tool": tool, "args": args})[:32]

    def check(self) -> CheckReport:
        return check_log(self.path, KEY.encode(), BUNDLE, EVIDENCE, checker_key=CHECKER_PUBLIC)


@pytest.fixture
def history(tmp_path: Path) -> History:
    built = History(tmp_path / "audit.jsonl")
    built.start()
    built.session()
    return built


def found(report: CheckReport) -> set[tuple[str, int]]:
    return {(v.rule, v.line) for v in report.violations}
