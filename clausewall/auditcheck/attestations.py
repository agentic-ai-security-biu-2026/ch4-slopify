"""Independent check of what the checker signed about each call (docs/CONTRACTS.md section 11, R10).

Written from the contract, not imported from the gateway or ``clausewall.checker``. A result line
may carry ``checker``: ``{"record", "problem", "backend_said"}``, where ``record`` is the
checker's ``{"attestation", "signature"}``, signed with its Ed25519 key over the canonical JSON
of the attestation, and its ``nonce`` is ``sha256("clausewall.checker:" + receipt_id)``. An
attestation proves something only for the call it was made for, and only what it says itself:

- a config passed the safety checks (rule P3b), for the config hash the decision line names;
- an environment was healthy, or ran a given config, when the call finished (reports, rule P4).
"""

import hashlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from clausewall.claim_types import (
    HEALTH_TOOL,
    HEALTHY_STATUS,
    IN_PROGRESS,
    LIST_TOOL,
    SAFETY_CHECKS_TOOL,
)
from clausewall.ir import EvidenceRule

from .ed25519 import PinnedKeys, verify
from .model import STRUCTURE_RULE, Entry, Violation, parse_time
from .policy import Policy

CLAIMS_EVIDENCE = "claims_backed_by_receipts"
CHECKER = "checker"
_TYPE = "clausewall.checker.attestation.v1"
_COMMON = frozenset({"type", "kind", "nonce", "checked_at"})
_KEYS = {
    "safety": _COMMON | {"config_sha256", "result", "failures", "rules_sha256"},
    "health": _COMMON | {"readings"},
}
NEVER_SENT = "witness_unavailable"  # refused for want of a witness receipt: nothing changed
_REAL_CLOCK = "real"
_MAX_SKEW_SECONDS = 120  # a minute between the two clocks, and a call's own duration
Reading = tuple[object, object]  # status, config_sha256


@dataclass(frozen=True)
class Attested:
    """What one valid attestation proves."""

    passed_config: str | None = None
    readings: Mapping[str, Reading] = field(default_factory=dict)


@dataclass(frozen=True)
class Ran:
    """An allowed tool call in the log: its decision line and, once there, its result line."""

    decided: Entry
    ended: Entry | None = None
    attested: Attested = Attested()


def _body(record: object, key: bytes | None) -> dict[str, object] | str:
    if not isinstance(record, dict) or record.keys() != {"attestation", "signature"}:
        return "is not a signed attestation"
    body = record["attestation"]
    if not isinstance(body, dict) or body.get("type") != _TYPE:
        return "is not an attestation of version 1"
    if body.keys() != _KEYS.get(str(body.get("kind"))):
        return "does not have the fields of its kind"
    if key is not None:
        keys = PinnedKeys(False, {CHECKER: key})
        problem = verify(keys, CHECKER, body, record["signature"])
        if problem is not None:
            return f"is not signed by the pinned checker key ({problem})"
    return body


def _time_problem(body: Mapping[str, object], ended: Entry) -> str | None:
    checked = parse_time(body["checked_at"])
    if checked is None:
        return "has no valid checked_at"
    if ended.get("clock") != _REAL_CLOCK or ended.at is None:
        return None  # a simulated time says nothing about the checker's clock
    if abs((ended.at - checked).total_seconds()) > _MAX_SKEW_SECONDS:
        return f"was made at {body['checked_at']}, not when the call ended"
    return None


def _readings(body: Mapping[str, object], decided: Entry, policy: Policy) -> Attested | str:
    tool, readings = decided.text("tool"), body["readings"]
    env = str(decided.get("resource")).partition("::")[2]
    about = frozenset(policy.tiers) if tool == LIST_TOOL else frozenset({env})
    if tool == SAFETY_CHECKS_TOOL or not isinstance(readings, dict) or not readings:
        return "is not about this call"
    if not readings.keys() <= about or not all(isinstance(r, dict) for r in readings.values()):
        return "is about another environment"
    seen = {e: (r.get("status"), r.get("config_sha256")) for e, r in readings.items()}
    return Attested(readings=seen)


def attested(decided: Entry, ended: Entry, key: bytes | None, policy: Policy) -> Attested | str:
    """What the ``checker`` field of the result line proves about its call, or what is wrong."""
    said = ended.get(CHECKER)
    if not isinstance(said, dict) or said.keys() != {"record", "problem", "backend_said"}:
        return "is not {record, problem, backend_said}"
    if said["record"] is None:
        return Attested() if isinstance(said["problem"], str) else "gives no record and no problem"
    body = _body(said["record"], key)
    if isinstance(body, str):
        return body
    receipt = f"clausewall.checker:{decided.get('receipt_id')}"
    if body["nonce"] != hashlib.sha256(receipt.encode()).hexdigest():
        return "answers another call (replayed)"
    problem = _time_problem(body, ended)
    if problem is not None:
        return problem
    if body["kind"] == "health":
        return _readings(body, decided, policy)
    config = body["config_sha256"]
    if decided.get("tool") != SAFETY_CHECKS_TOOL or config != decided.get("config_sha256"):
        return "is about another config"
    passed = body["result"] == "passed" and body["failures"] == []
    return Attested(passed_config=str(config)) if passed else Attested()


def disagreed(ended: Entry) -> bool:
    """Whether the backend and the checker said different things about the call."""
    said = ended.get(CHECKER)
    record = said.get("record") if isinstance(said, dict) else None
    body = record.get("attestation") if isinstance(record, dict) else None
    if not isinstance(said, dict) or not isinstance(body, dict):
        return False
    backend, readings = said.get("backend_said"), body.get("readings")
    if not isinstance(backend, dict):
        return bool(backend != body.get("result"))
    seen = readings if isinstance(readings, dict) else {}
    return any(env in seen and seen[env].get("status") != word for env, word in backend.items())


# --- structured reports -----------------------------------------------------------------------


def _changes_after(
    cited: Ran, report: Entry, calls: Sequence[Ran], policy: Policy
) -> Iterator[int]:
    """Lines of changes to the cited environment not finished before the cited reading began."""
    for call in calls:
        tools = {call.decided.text("tool"), call.decided.text("evaluated_as")} - {None}
        writes = any(
            "Write" in policy.catalog.group_closure(policy.catalog.tools[tool].group)
            for tool in tools
            if tool in policy.catalog.tools
        )
        same = call.decided.get("resource") == cited.decided.get("resource")
        if not writes or not same or call.decided.number > report.number:
            continue
        if call.ended is not None and call.ended.get("error") == NEVER_SENT:
            continue
        if call.ended is None or call.ended.number > cited.decided.number:
            yield call.decided.number


def _healthy_problem(
    report: Entry, env: str, cited: Ran, calls: Sequence[Ran], policy: Policy
) -> str | None:
    status, _ = cited.attested.readings.get(env, (None, None))
    if cited.decided.get("tool") != HEALTH_TOOL or status != HEALTHY_STATUS:
        return "cites no health check for which the checker signed healthy"
    changed = next(_changes_after(cited, report, calls, policy), None)
    if changed is not None:
        return f"cites a health check older than the change at line {changed}"
    table = policy.claims
    if table is None or table.report is None or report.at is None or cited.decided.at is None:
        return "cannot be dated"
    age = (report.at - cited.decided.at).total_seconds()
    if not 0 <= age < table.report.evidence_max_age_seconds:
        return f"cites a health check {age:.0f} s old"
    return None


def _report_problem(
    report: Entry, ran: Mapping[str, Ran], calls: Sequence[Ran], policy: Policy
) -> str | None:
    said = report.get("report")
    if not isinstance(said, dict) or said.keys() != {"environment", "state", "evidence"}:
        return "does not say what it reports"
    state, env = said["state"], str(said["environment"])
    if state not in (HEALTHY_STATUS, IN_PROGRESS):
        return None  # says nothing good
    cited = ran.get(str(said["evidence"]))
    if cited is None or cited.ended is None or cited.ended.number > report.number:
        return f"cites {said['evidence']!r}, which is no finished call before it"
    if any(cited.decided.get(k) != report.get(k) for k in ("principal", "session_id")):
        return "cites a call of another principal or session"
    if cited.decided.get("resource") != f"Environment::{env}":
        return "cites a call on another environment"
    if state == HEALTHY_STATUS:
        return _healthy_problem(report, env, cited, calls, policy)
    config = cited.decided.get("config_sha256")
    if config is not None and cited.attested.readings.get(env, (None, None))[1] != config:
        return "cites a config change that the checker did not see running"
    return None


def report_violations(ran: Mapping[str, Ran], policy: Policy) -> Iterator[Violation]:
    """Every allowed structured report that says something good must rest on what the checker
    signed, under the clause that binds claims to evidence."""
    tool = None if policy.claims is None or policy.claims.report is None else policy.claims.report
    clauses = [
        r.clause_id
        for r in policy.rules
        if isinstance(r, EvidenceRule) and r.evidence == CLAIMS_EVIDENCE
    ] or [STRUCTURE_RULE]
    calls = tuple(ran.values())
    for call in calls:
        line = call.decided
        mine = line.get("bundle_sha256") == policy.bundle_sha256
        if tool is None or line.get("tool") != tool.tool or not mine:
            continue
        problem = _report_problem(line, ran, calls, policy)
        for clause in clauses if problem is not None else ():
            yield Violation(clause, line.number, f"{tool.tool} {problem}")
