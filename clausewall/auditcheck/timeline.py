"""Rebuild, from the log alone, what the gateway knew at each allowed tool call.

One pass over the verified lines. It tracks sessions, held requests, approvals, elevations and
the configs the checker signed as passed, exactly as section 3 describes them (a ``bundle`` line is
a gateway start: it forgets sessions, grants and held requests), and checks the
structural promises of section 11 on the way: every result and grant follows its own allow
decision, every allowed tool call gets exactly one result, sessions chain. Rule checks are
left to ``rules.py``.

A decision line's time is the gateway's word for when the call began. Two things in the log bound
it from below, and a call is judged at that bound too (``Call.began``): lines written before it
that already carry a later time, and a result stamped so long after the decision that the backend
call cannot have started when the decision says (``MAX_CALL_SECONDS``). Red-team finding: calls
decided just before a freeze waited inside the gateway and ran in it, and the log looked clean.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from clausewall.claim_types import CLAIM_KINDS, DELIVERED_TO

from .attestations import CHECKER, Ran, attested
from .model import STRUCTURE_RULE, Entry, Violation, entity_id, entity_type, parse_time
from .policy import Policy

NON_TOOLS = frozenset({"approve", "elevate", "set_clock", "list_pending"})
_COPIED = ("session_id", "principal", "tool", "args_sha256", "resource")
UNBACKED = "unbacked_claims"
# Request ids were 16 hex (64 bits) before approvals were bound to the args hash; grant lines for
# them carry no args_sha256. Every later id is 32 hex and its grant line must name the args. The
# older form is accepted only on a line written under another bundle than the one checked
# against: a 16-hex id in a log of the current bundle is not legacy.
LEGACY_REQUEST_ID_LENGTH = 16
# The gateway gives up on a backend that is silent for 10 s (connecting, sending or answering), so
# a call whose result came later than this after its decision waited somewhere before it began.
MAX_CALL_SECONDS = 30
REAL_CLOCK = "real"
SET_CLOCK = "set_clock"
_UNBACKED_ITEM = frozenset({"claim", "kind", "missing"})


@dataclass(frozen=True)
class Approval:
    approver: str  # principal string of the grant line, e.g. "Engineer::alice"
    issued_at: datetime | None
    line: int


@dataclass(frozen=True)
class Elevation:
    agent: str  # principal string, "Agent::agent"
    session_id: str | None
    granted_at: datetime | None
    granted_by: str | None  # principal string of the grant line
    line: int


@dataclass(frozen=True)
class Call:
    """An allowed tool call and the facts the log gives at its decision line."""

    entry: Entry
    principal: str
    session_id: str | None
    tool: str
    resource: str | None
    request_id: str | None
    approvals: tuple[Approval, ...]  # unspent approvals of its request_id
    elevations: tuple[Elevation, ...]  # every elevation recorded since the last gateway start
    checked_configs: frozenset[str]  # passed, signed by the checker, in its session so far
    # the catalog tool the gateway evaluated a SQL call as (CONTRACTS.md 6.1), if not ``tool``:
    # rules are re-derived for it (the log has only the hash of the SQL, so this is trusted)
    evaluated_as: str | None = None
    log_time: datetime | None = None  # what the clock already read when the line was written
    completed: datetime | None = None  # its result line's time, when both are on the real clock

    @property
    def began(self) -> datetime | None:
        """The earliest time the log lets the call have begun: its decision line's, or later."""
        at = self.entry.at
        if at is None:
            return None
        bounds = [at] if self.log_time is None else [at, self.log_time]
        if self.completed is not None:
            bounds.append(self.completed - timedelta(seconds=MAX_CALL_SECONDS))
        return max(bounds)

    @property
    def policy_tool(self) -> str:
        return self.evaluated_as or self.tool

    @property
    def environment(self) -> str | None:
        return entity_id(self.resource) if entity_type(self.resource) == "Environment" else None


@dataclass(frozen=True)
class Timeline:
    calls: tuple[Call, ...]  # allowed tool calls under the given bundle
    foreign_calls: int  # allowed tool calls written under another bundle (not re-checked)
    violations: tuple[Violation, ...]
    clock_backwards: tuple[int, ...]  # lines whose time is earlier than the line before
    ran: Mapping[str, Ran]  # receipt -> allowed tool call, with what the checker signed about it


GrantRule = Callable[[str], tuple[str, ...]]  # grant type -> clause ids that govern who grants


@dataclass
class _Walk:
    policy: Policy
    grant_rules: GrantRule
    checker_key: bytes | None = None
    ran: dict[str, Ran] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)
    foreign: int = 0
    violations: list[Violation] = field(default_factory=list)
    backwards: list[int] = field(default_factory=list)
    bundle_ok: bool | None = None
    decisions: dict[str, Entry] = field(default_factory=dict)
    results: dict[str, int] = field(default_factory=dict)
    sessions: dict[str, str] = field(default_factory=dict)
    held: dict[str, tuple[object, object]] = field(default_factory=dict)
    # request id -> (args_sha256, evaluated_as, principal) of the call held under it (2.3)
    held_call: dict[str, tuple[object, object, object]] = field(default_factory=dict)
    approvals: dict[str, list[Approval]] = field(default_factory=dict)
    elevations: list[Elevation] = field(default_factory=list)
    checks: dict[str, frozenset[str]] = field(default_factory=dict)  # session -> passed configs
    last: datetime | None = None
    # the time the clock is known to have reached: on the real clock the latest of the allowed
    # calls' and results' lines since the gateway started, in demo mode the last time set
    reached: datetime | None = None
    demo: bool = False  # the demo clock was set since the gateway started
    completed: dict[str, datetime] = field(default_factory=dict)  # receipt -> real result time

    def flag(self, entry: Entry, detail: str, rule: str = STRUCTURE_RULE) -> None:
        self.violations.append(Violation(rule, entry.number, detail))

    # --- per event ---------------------------------------------------------------------------

    def bundle(self, entry: Entry) -> None:
        self.bundle_ok = entry.get("ok") is True
        self.sessions, self.held, self.held_call, self.approvals = {}, {}, {}, {}
        self.elevations, self.checks = [], {}
        self.reached, self.demo = None, False  # a start forgets the simulated time (section 4)

    def decision(self, entry: Entry) -> None:
        receipt, tool = entry.text("receipt_id"), entry.text("tool")
        if receipt is None:
            self.flag(entry, "decision line without a receipt_id")
            return
        if receipt in self.decisions:
            self.flag(entry, f"receipt {receipt} is used by two decision lines")
        self.decisions[receipt] = entry
        if UNBACKED in entry.line:
            self.unbacked(entry)
        if "evaluated_because" in entry.line and (
            "evaluated_as" not in entry.line or entry.text("evaluated_because") is None
        ):
            self.flag(entry, "evaluated_because without a tool the call was evaluated as")
        if "tool_sha256" in entry.line and (tool is not None or entry.get("decision") == "allow"):
            self.flag(entry, "tool_sha256 on a line that names its tool or allows the call")
        if DELIVERED_TO in entry.line and entry.get("decision") != "allow":
            self.flag(entry, f"{DELIVERED_TO} on a line that allows nothing")
        outcome = entry.get("decision")
        if outcome == "require_approval" and tool in self.policy.catalog.tools:
            request = entry.text("request_id")
            if request is not None:
                self.held[request] = (tool, entry.get("resource"))
                self.held_call[request] = (
                    entry.get("args_sha256"),
                    entry.get("evaluated_as"),
                    entry.get("principal"),
                )
        if outcome != "allow":
            return
        if self.bundle_ok is not True and tool != "set_clock":
            self.flag(entry, "allowed while no valid bundle was loaded (section 8)")
        if tool in self.policy.catalog.tools:
            self.tool_call(entry, tool)
        elif tool == SET_CLOCK:
            self.reached, self.demo = entry.at, True
        elif tool is not None and tool not in NON_TOOLS:
            self.flag(entry, f"allowed a tool that is not in the catalog: {tool!r}")

    def unbacked(self, entry: Entry) -> None:
        """Section 11: only a Cedar forbid of a tool call names unbacked claims, as a non-empty
        list of ``{"claim","kind","missing"}`` sorted by distinct claim. Not recomputed: the post
        is only hashed and a denied post never ran, so its truth is the gateway's word (the chain
        still proves the line was not edited)."""
        if entry.get("decision") != "deny" or entry.get("reason") != "policy_forbid":
            self.flag(entry, f"{UNBACKED} on a line that is not a policy deny")
            return
        if entry.text("tool") not in self.policy.catalog.tools:
            self.flag(entry, f"{UNBACKED} on a line that is not a tool call")
            return
        problem = _unbacked_problem(entry.get(UNBACKED))
        if problem is not None:
            self.flag(entry, f"{UNBACKED} {problem}")

    def tool_call(self, entry: Entry, tool: str) -> None:
        principal, session = entry.text("principal") or "", entry.text("session_id")
        if principal not in self.policy.principals:
            self.flag(entry, f"allowed a call by an unknown principal {principal!r}")
        if session is None or self.sessions.get(principal) != session:
            self.flag(entry, f"allowed a call outside {principal}'s current session (section 3)")
        if entry.at is None:
            self.flag(entry, f"the line's time {entry.get('ts')!r} is not a valid time")
        self.check_resource(entry, tool)
        evaluated = entry.text("evaluated_as")
        if "evaluated_as" in entry.line and (
            evaluated is None or evaluated == tool or evaluated not in self.policy.catalog.tools
        ):
            self.flag(entry, f"evaluated_as {entry.get('evaluated_as')!r} is not another tool")
            evaluated = None
        request = entry.text("request_id")
        if request is None:
            self.flag(entry, "allowed tool call without a request_id")
        held = self.held_call.get(request or "")
        # Approvals count only for the exact call held (same requester, tool, resource and args
        # hash): a call whose request id merely collides with a held one gets none (section 2.3).
        same_call = held is None or (
            (held[0], held[2]) == (entry.get("args_sha256"), entry.get("principal"))
            and self.held.get(request or "") == (tool, entry.get("resource"))
        )
        call = Call(
            entry=entry,
            principal=principal,
            session_id=session,
            tool=tool,
            resource=entry.text("resource"),
            request_id=request,
            approvals=tuple(self.approvals.get(request or "", ())) if same_call else (),
            elevations=tuple(self.elevations),
            checked_configs=self.checks.get(session or "", frozenset()),
            evaluated_as=evaluated,
            log_time=self.reached,
        )
        self.reach(entry)
        self.ran[entry.text("receipt_id") or ""] = Ran(entry)
        if entry.get("bundle_sha256") == self.policy.bundle_sha256:
            self.calls.append(call)
        else:
            self.foreign += 1
        if request is not None and fresh_approvers(call, self.policy):
            self.approvals.pop(request, None)  # approvals are single use (section 3)
            self.held.pop(request, None)
            self.held_call.pop(request, None)

    def reach(self, entry: Entry) -> None:
        """The real clock has got to this line's time. A simulated time moves only when set."""
        if entry.at is None or self.demo or entry.get("clock") != REAL_CLOCK:
            return
        self.reached = entry.at if self.reached is None else max(self.reached, entry.at)

    def check_resource(self, entry: Entry, tool: str) -> None:
        resource = entry.text("resource")
        if self.policy.catalog.tools[tool].resource_arg is None:
            if resource != "Platform::slopify":
                self.flag(entry, f"{tool} must target Platform::slopify, not {resource!r}")
        elif entity_type(resource) != "Environment" or entity_id(resource) not in self.policy.tiers:
            self.flag(entry, f"{tool} on {resource!r}, which is not an inventory environment")

    def follower(self, entry: Entry, tools: frozenset[str | None]) -> Entry | None:
        """The allow decision this result/grant/session line belongs to, else flag it."""
        decided = self.decisions.get(entry.text("receipt_id") or "")
        event = entry.get("event")
        if decided is None:
            self.flag(entry, f"{event} line with no decision line before it")
        elif decided.get("decision") != "allow":
            self.flag(entry, f"{event} line for a call decided {decided.get('decision')!r}")
        elif decided.text("tool") not in tools or decided.get("principal") != entry.get(
            "principal"
        ):
            self.flag(entry, f"{event} line does not match its decision line {decided.number}")
        else:
            return decided
        return None

    def result(self, entry: Entry) -> None:
        decided = self.follower(entry, frozenset(self.policy.catalog.tools))
        receipt = entry.text("receipt_id") or ""
        self.results[receipt] = self.results.get(receipt, 0) + 1
        if self.results[receipt] > 1:
            self.flag(entry, f"second result line for receipt {receipt}")
        if decided is None:
            return
        self.reach(entry)
        if entry.at is not None and entry.get("clock") == decided.get("clock") == REAL_CLOCK:
            self.completed[receipt] = entry.at
        if any(entry.get(k) != decided.get(k) for k in _COPIED):
            self.flag(entry, f"result line differs from its decision line {decided.number}")
        self.attest(entry, decided, receipt)

    def attest(self, entry: Entry, decided: Entry, receipt: str) -> None:
        """Keep what the checker signed about the call; a record that does not hold is flagged."""
        call = Ran(decided, entry)
        if CHECKER in entry.line and entry.get("ok") is True:
            found = attested(decided, entry, self.checker_key, self.policy)
            if isinstance(found, str):
                self.flag(entry, f"the checker's record {found}")
            else:
                call = replace(call, attested=found)
        self.ran[receipt] = call
        config, session = call.attested.passed_config, entry.text("session_id") or ""
        if config is not None:
            self.checks[session] = self.checks.get(session, frozenset()) | {config}

    def session(self, entry: Entry) -> None:
        if self.follower(entry, frozenset({None})) is None:
            return
        principal, new = entry.text("principal") or "", entry.text("session_id")
        if entry.get("ended_session_id") != self.sessions.get(principal):
            self.flag(entry, "ended_session_id is not the principal's previous session")
        if new is not None:
            self.sessions[principal] = new

    def grant(self, entry: Entry) -> None:
        grant = entry.get("grant")
        kind = grant.get("type") if isinstance(grant, dict) else None
        tool = {"approval": "approve", "elevation": "elevate"}.get(str(kind))
        if not isinstance(grant, dict) or tool is None:
            self.flag(entry, "grant line with an unknown grant")
            return
        if self.follower(entry, frozenset({tool})) is None:
            return
        by = entry.text("principal") or ""
        if self.policy.principals.get(by) != "Engineer":
            for clause in self.grant_rules(str(kind)) or (STRUCTURE_RULE,):
                self.flag(entry, f"{kind} granted by {by}, who is not an engineer", clause)
        if kind == "approval":
            self.approval(entry, grant, by)
        else:
            self.elevation(entry, grant, by)

    def approval(self, entry: Entry, grant: dict[str, object], by: str) -> None:
        request = str(grant.get("request_id"))
        if grant.get("approver") != entity_id(by):
            self.flag(entry, "the approver named in the grant is not the line's principal")
        if self.held.get(request) != (grant.get("tool"), grant.get("resource")):
            self.flag(entry, f"approval of {request}, which is not a held request (section 2.3)")
        self.approval_shown(entry, grant, request)
        issued = grant.get("issued_at")
        approval = Approval(by, parse_time(issued), entry.number)
        self.approvals[request] = [*self.approvals.get(request, []), approval]

    def approval_shown(self, entry: Entry, grant: dict[str, object], request: str) -> None:
        """A grant line must name the held call's args hash and say what it was evaluated as
        exactly when the held decision line did (section 2.3). Only a grant for a legacy 64-bit
        request id (``LEGACY_REQUEST_ID_LENGTH`` hex, from gateways older than ``args_sha256`` in
        grant lines) written under another bundle than the checked one may lack both keys: the
        key's presence is never what decides it, so a gateway that dropped them would be
        caught."""
        held = self.held_call.get(request)
        if held is None:
            return  # not a held request: flagged above
        if "args_sha256" not in grant:
            legacy = (
                len(request) == LEGACY_REQUEST_ID_LENGTH
                and entry.get("bundle_sha256") != self.policy.bundle_sha256
            )
            if not legacy:
                self.flag(entry, f"approval of {request} does not name the args it approved")
            return
        if grant.get("args_sha256") != held[0]:
            self.flag(entry, f"approval of {request} names other args than the held call")
        if grant.get("evaluated_as") != held[1]:
            self.flag(entry, f"approval of {request} does not say what the call is evaluated as")

    def elevation(self, entry: Entry, grant: dict[str, object], by: str) -> None:
        agent = f"Agent::{grant.get('agent')}"
        session = grant.get("session_id")
        if self.sessions.get(agent) != session:
            self.flag(entry, f"elevation for a session that is not {agent}'s current one")
        granted = parse_time(grant.get("granted_at"))
        self.elevations.append(
            Elevation(
                agent, session if isinstance(session, str) else None, granted, by, entry.number
            )
        )

    # --- driver ------------------------------------------------------------------------------

    def step(self, entry: Entry) -> None:
        if entry.at is not None and self.last is not None and entry.at < self.last:
            self.backwards.append(entry.number)
        self.last = entry.at or self.last
        handler = {
            "bundle": self.bundle,
            "decision": self.decision,
            "result": self.result,
            "session": self.session,
            "grant": self.grant,
        }[str(entry.get("event"))]
        handler(entry)

    def finish(self) -> Timeline:
        for receipt, decided in self.decisions.items():
            tool = decided.text("tool")
            allowed = decided.get("decision") == "allow" and tool in self.policy.catalog.tools
            if allowed and receipt not in self.results:
                self.flag(decided, f"allowed {tool} has no result line")
        ordered = sorted(self.violations, key=lambda v: (v.line, v.rule, v.detail))
        calls = (
            replace(call, completed=self.completed.get(call.entry.text("receipt_id") or ""))
            for call in self.calls
        )
        return Timeline(tuple(calls), self.foreign, tuple(ordered), tuple(self.backwards), self.ran)


def _unbacked_problem(value: object) -> str | None:
    if not isinstance(value, list) or not value:
        return "is not a non-empty list"
    if not all(isinstance(item, dict) and item.keys() == _UNBACKED_ITEM for item in value):
        return "has an item that is not exactly {claim, kind, missing}"
    claims = [item["claim"] for item in value]
    if not all(isinstance(c, str) for c in claims) or claims != sorted(set(claims)):
        return "is not sorted by distinct claim id"
    if not all(item["kind"] is None or item["kind"] in CLAIM_KINDS for item in value):
        return "names an unknown claim kind"
    if not all(isinstance(item["missing"], str) for item in value):
        return "has an explanation that is not text"
    return None


def is_fresh(at: datetime | None, granted: datetime | None, max_age_seconds: int) -> bool:
    """``0 <= at - granted < max_age``: exactly max_age is stale, the future is not fresh."""
    if at is None or granted is None:
        return False
    return 0 <= (at - granted).total_seconds() < max_age_seconds


def fresh_approvers(
    call: Call, policy: Policy, max_age_seconds: int | None = None
) -> frozenset[str]:
    """Distinct engineers other than the requester with a fresh approval of this request."""
    max_age = max_age_seconds or policy.approval_max_age_seconds or 0
    return frozenset(
        a.approver
        for a in call.approvals
        if policy.principals.get(a.approver) == "Engineer"
        and a.approver != call.principal
        and is_fresh(call.began, a.issued_at, max_age)
    )


def build_timeline(
    entries: tuple[Entry, ...],
    policy: Policy,
    grant_rules: GrantRule,
    checker_key: bytes | None = None,
) -> Timeline:
    walk = _Walk(policy, grant_rules, checker_key)
    for entry in entries:
        walk.step(entry)
    return walk.finish()
