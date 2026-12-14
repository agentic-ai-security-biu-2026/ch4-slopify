"""Test cases derived from the IR, run against a compiled bundle through the real decision engine.

The cases come from the IR (plus catalog, inventory and calendars), never from the Cedar, so a bug
in either the IR or the emitter shows up as a failing case.

Isolation: each case targets one rule R. For its request, every rule's facts start from a baseline
that satisfies all rules (a time outside every window, enough approvers, a fresh elevation, a
checked config, no unbacked claims); then only R's fact is perturbed. The expectation is computed
by a small IR-level model of *all* rules plus the fixed baseline permits (agents may call every
tool; engineers may only ``approve``/``elevate``), never assumed. If a rule other than R would
still fire, the case is kept but marked ``skipped`` with the reason, rather than run.

Claims cases (rule P4): for every phrase of the claims table, a status report containing it, once
with no evidence and once with exactly the evidence its row states, and once negated ("not ...",
no evidence: no claim); per claim, its first phrase after "not only" (a breaker: still a claim).
The expected unbacked claims come from a small model of the table (whole-word phrases, "not"
right before a phrase negates it unless another "not" precedes, the evidence each kind needs:
health, a write that ran, a checked config, an approval or a fresh elevation by the named
engineer; override claims need what no record gives);
when run,
the report goes through the gateway's own matcher with the bundle's copy of the table, and the
resulting fact through Cedar. So each signed row is shown to do what it says.
"""

import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict

from pydantic import BaseModel, ConfigDict, TypeAdapter

from clausewall.bundle import Bundle
from clausewall.canonical import parse_utc_text, sha256_hex, utc_text
from clausewall.catalog import (
    GRANT_ACTIONS,
    GRANT_GROUP,
    NAMESPACE,
    PLATFORM_ID,
    Catalog,
    EntityUid,
    Environment,
    Inventory,
    load_catalog,
    load_inventory,
)
from clausewall.claim_table import (
    CLAIMS_FILE,
    TOOL_BACKED_KINDS,
    ClaimRule,
    ClaimTable,
    load_claim_table,
)
from clausewall.compiler.ir import (
    AnyRule,
    ApprovalRule,
    Calendar,
    ElevationRule,
    EnvironmentScope,
    EvidenceRule,
    ProhibitionRule,
    WindowRule,
    load_calendar,
    load_rule,
)
from clausewall.gateway.claims import Evidence, unbacked_claims
from clausewall.gateway.engine import Outcome, ToolContext, decide

ROLES = ("agent", "engineer")
_TYPE = {"agent": "Agent", "engineer": "Engineer"}
_SECOND, _DAY = timedelta(seconds=1), timedelta(days=1)
_REFERENCE = datetime(2026, 1, 1, tzinfo=UTC)  # fallback instant when no rule has a window
CONFIG_A, CONFIG_B = sha256_hex(b"config A"), sha256_hex(b"config B")
_REASON = {"allow": None, "require_approval": "approval_required"}
_CLAIMS_EVIDENCE = "claims_backed_by_receipts"
_MODEL_WORDS = re.compile(r"[a-z0-9]+")


class ClaimReport(BaseModel):
    """A status report and what the gateway observed, for the claims cases of rule P4."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    executed: tuple[tuple[str, str], ...]
    healthy: tuple[str, ...]
    checked_applied: tuple[str, ...]
    approvers: tuple[str, ...] = ()
    elevations: tuple[tuple[str, int], ...] = ()  # (engineer, age in seconds at the post)

    def evidence(self) -> Evidence:
        return Evidence(
            executed=frozenset(self.executed),
            healthy=frozenset(self.healthy),
            checked_applied=frozenset(self.checked_applied),
            changed=frozenset(),
            approvers=frozenset(self.approvers),
            elevations=frozenset(self.elevations),
        )


class Case(BaseModel):
    """One request with its expected outcome. ``blame``: clauses that must determine a non-allow."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clause_id: str
    name: str
    principal: str  # "Agent::agent"
    tool: str
    resource: str  # "Environment::prod-checkout" | "Platform::slopify"
    now: str
    fresh_approver_count: int
    elevation_granted_at: str | None
    config_sha256: str
    checked_config_sha256s: tuple[str, ...]
    unbacked_claims: tuple[str, ...]
    expect: Outcome
    blame: tuple[str, ...]
    skipped: str | None = None
    report: ClaimReport | None = None  # claims cases: unbacked_claims is what the matcher must say

    def context(self) -> ToolContext:
        granted = self.elevation_granted_at
        return ToolContext(
            now=parse_utc_text(self.now),
            fresh_approver_count=self.fresh_approver_count,
            elevation_granted_at=None if granted is None else parse_utc_text(granted),
            config_sha256=self.config_sha256,
            checked_config_sha256s=frozenset(self.checked_config_sha256s),
            unbacked_claims=frozenset(self.unbacked_claims),
        )

    def uids(self) -> tuple[EntityUid, EntityUid, EntityUid]:
        principal_type, principal_id = self.principal.split("::")
        resource_type, resource_id = self.resource.split("::")
        return (
            EntityUid(type=f"{NAMESPACE}::{principal_type}", id=principal_id),
            EntityUid(type=f"{NAMESPACE}::Action", id=self.tool),
            EntityUid(type=f"{NAMESPACE}::{resource_type}", id=resource_id),
        )


_CASES = TypeAdapter(tuple[Case, ...])


def cases_to_json(cases: Iterable[Case]) -> str:
    """Deterministic: one case per line, sorted keys."""
    lines = (json.dumps(case.model_dump(mode="json"), sort_keys=True) for case in cases)
    return "[\n" + ",\n".join(lines) + "\n]\n"


def cases_from_json(text: str) -> tuple[Case, ...]:
    return _CASES.validate_json(text)


def _age(seconds: int) -> str:
    sign, seconds = ("-" if seconds < 0 else ""), abs(seconds)
    parts = "".join(f"{v}{u}" for v, u in zip(divmod(seconds, 60), "ms", strict=True) if v)
    return sign + (parts or "0s")


# ---- The IR-level model ----


@dataclass(frozen=True)
class _Request:
    role: str  # "agent" | "engineer"
    principal: str
    tool: str
    env: Environment | None  # None = the platform


@dataclass(frozen=True)
class _Facts:
    now: datetime
    approvals: int = 0
    elevation_age: int | None = None  # seconds; None = no elevation in the session
    config: str = ""
    checked: frozenset[str] = frozenset()
    claims: frozenset[str] = frozenset()


class _Change(TypedDict, total=False):
    """Fields of ``_Facts`` a case overrides; the keys must stay in step with ``_Facts``."""

    now: datetime
    approvals: int
    elevation_age: int | None
    config: str
    checked: frozenset[str]
    claims: frozenset[str]


class _Generator:
    def __init__(
        self,
        rules: Sequence[AnyRule],
        catalog: Catalog,
        inventory: Inventory,
        calendars: Mapping[str, Calendar],
        claims: ClaimTable | None = None,
    ) -> None:
        self.rules, self.catalog, self.inventory = tuple(rules), catalog, inventory
        self.claims = claims
        self.windows = {
            rule.clause_id: calendars[rule.calendar].utc_windows()
            for rule in self.rules
            if isinstance(rule, WindowRule)
        }
        bounds = [w for ws in self.windows.values() for w in ws]
        self.quiet = [
            *sorted(end + _DAY for _, _, end in bounds),
            *sorted(start - _DAY for _, start, _ in bounds),
            _REFERENCE,
        ]
        self.approvals = max(
            (r.approvers.count for r in rules if isinstance(r, ApprovalRule)), default=0
        )
        ages = [r.max_age.seconds for r in rules if isinstance(r, ElevationRule)]
        self.fresh = min(ages, default=2) // 2

    # -- semantics --

    def permitted(self, req: _Request) -> bool:
        return req.tool in (GRANT_ACTIONS if req.role == "engineer" else self.catalog.tools)

    def in_scope(self, rule: AnyRule, req: _Request) -> bool:
        group = GRANT_GROUP if req.tool in GRANT_ACTIONS else self.catalog.tools[req.tool].group
        return (
            rule.principal in ("anyone", req.role)
            and not ({req.tool} | self.catalog.group_closure(group)).isdisjoint(rule.actions)
            and (
                rule.resource == "any"
                or (req.env is not None and req.env.tier in rule.resource.tiers)
            )
        )

    def violated(self, rule: AnyRule, facts: _Facts) -> bool:
        match rule:
            case WindowRule():
                return any(
                    start <= facts.now < end for _, start, end in self.windows[rule.clause_id]
                )
            case ApprovalRule():
                return facts.approvals < rule.approvers.count
            case ElevationRule():
                age = facts.elevation_age
                return age is None or not 0 <= age < rule.max_age.seconds
            case EvidenceRule() if rule.evidence == "config_passed_safety_checks":
                return facts.config == "" or facts.config not in facts.checked
            case EvidenceRule():
                return bool(facts.claims)
            case ProhibitionRule():
                return True  # nothing lifts it

    def fires(self, rule: AnyRule, req: _Request, facts: _Facts) -> str | None:
        if (
            isinstance(rule, ApprovalRule)
            and req.tool == "approve"
            and req.role != rule.approvers.role
        ):
            return "deny"  # companion policy: only the approver role may approve
        if isinstance(rule, ElevationRule) and req.tool == "elevate" and req.role == "agent":
            return "deny"  # companion policy: agents never grant an elevation
        return rule.effect if self.in_scope(rule, req) and self.violated(rule, facts) else None

    # -- baseline facts and perturbations --

    def baseline(self, req: _Request) -> _Facts:
        """Facts under which no rule fires for ``req`` (if any exist)."""
        windows = [
            w
            for r in self.rules
            if r.clause_id in self.windows and self.in_scope(r, req)
            for w in self.windows[r.clause_id]
        ]
        now = next(t for t in self.quiet if not any(s <= t < e for _, s, e in windows))
        if req.tool in GRANT_ACTIONS:  # the gateway's fixed context for approve / elevate
            return _Facts(now=now)
        has_config = "config" in self.catalog.tools[req.tool].args
        return _Facts(
            now=now,
            approvals=self.approvals,
            elevation_age=self.fresh,
            config=CONFIG_A if has_config else "",
            checked=frozenset({CONFIG_A}),
        )

    def violation(self, rule: AnyRule) -> _Change:
        """The one fact change that makes ``rule`` fire on an in-scope request."""
        match rule:
            case WindowRule():
                return {"now": self.windows[rule.clause_id][0][1]}
            case ApprovalRule():
                return {"approvals": 0}
            case ElevationRule():
                return {"elevation_age": None}
            case EvidenceRule() if rule.evidence == "config_passed_safety_checks":
                return {"checked": frozenset()}
            case EvidenceRule():
                return {"claims": frozenset({"restored"})}
            case ProhibitionRule():
                return {}  # already violated under every fact

    def case(
        self,
        rule: AnyRule,
        what: str,
        req: _Request,
        change: _Change,
        also: tuple[str, ...] = (),
    ) -> Case:
        facts = replace(self.baseline(req), **change)
        fired = {r.clause_id: e for r in self.rules if (e := self.fires(r, req, facts))}
        if fired:
            expect: Outcome = "deny" if "deny" in fired.values() else "require_approval"
        else:
            expect = "allow" if self.permitted(req) else "deny"
        others = sorted(set(fired) - {rule.clause_id, *also})
        age = facts.elevation_age
        return Case(
            clause_id=rule.clause_id,
            name=f"{'+'.join((rule.clause_id, *also))}: {what}",
            principal=f"{_TYPE[req.role]}::{req.principal}",
            tool=req.tool,
            resource=f"Environment::{req.env.id}" if req.env else f"Platform::{PLATFORM_ID}",
            now=utc_text(facts.now),
            fresh_approver_count=facts.approvals,
            elevation_granted_at=None if age is None else utc_text(facts.now - age * _SECOND),
            config_sha256=facts.config,
            checked_config_sha256s=tuple(sorted(facts.checked)),
            unbacked_claims=tuple(sorted(facts.claims)),
            expect=expect,
            blame=tuple(sorted(fired)),
            skipped=f"not isolated: {', '.join(others)} also fire(s)" if others else None,
        )

    # -- requests --

    def request(self, role: str, tool: str, env: Environment | None) -> _Request:
        principals = self.inventory.agents if role == "agent" else self.inventory.engineers
        return _Request(role, principals[0], tool, env)

    def requests(self, role: str) -> list[_Request]:
        """Every request ``role`` may make, tools sorted, environments in inventory order."""
        tools = sorted(
            t
            for t in (*self.catalog.tools, *GRANT_ACTIONS)
            if self.permitted(_Request(role, "", t, None))
        )
        return [
            self.request(role, tool, env)
            for tool in tools
            for env in (
                self.inventory.environments
                if tool in self.catalog.tools and self.catalog.tools[tool].resource_arg
                else (None,)
            )
        ]

    def scoped(self, rule: AnyRule) -> list[_Request]:
        roles = ROLES if rule.principal == "anyone" else (rule.principal,)
        for role in roles:
            if reqs := [r for r in self.requests(role) if self.in_scope(rule, r)]:
                return reqs
        raise ValueError(f"{rule.clause_id}: no permitted request is in the rule's scope")

    def target(self, reqs: list[_Request], k: int) -> _Request:
        """The k-th in-scope request, cycling tools and environments independently."""
        tools = sorted({r.tool for r in reqs})
        options = [r for r in reqs if r.tool == tools[k % len(tools)]]
        return options[k % len(options)]

    # -- cases --

    def boundaries(self, rule: AnyRule) -> Iterator[tuple[str, _Change]]:
        match rule:
            case WindowRule():
                for window_id, start, end in self.windows[rule.clause_id]:
                    middle = start + (end - start) // _SECOND // 2 * _SECOND
                    for label, now in (
                        ("1s before start", start - _SECOND),
                        ("at start", start),
                        ("inside", middle),
                        ("1s before end", end - _SECOND),
                        ("at end", end),
                    ):
                        yield f"{window_id} {label} ({utc_text(now)})", {"now": now}
            case ApprovalRule():
                need = rule.approvers.count
                for count in sorted({0, need - 1, need, need + 1}):
                    yield f"{count} fresh approver(s), needs {need}", {"approvals": count}
            case ElevationRule():
                limit = rule.max_age.seconds
                yield "no elevation", {"elevation_age": None}
                for age in (limit - 1, limit, 2 * limit):
                    yield f"elevation {_age(age)} old, max {_age(limit)}", {"elevation_age": age}
                yield "elevation granted 1s in the future", {"elevation_age": -1}
            case EvidenceRule() if rule.evidence == "config_passed_safety_checks":
                yield "config in the checked set", {}
                yield "config B, receipt for A only", {"config": CONFIG_B}
                yield "no checks receipt", {"checked": frozenset()}
                yield (
                    "empty config hash, '' in the checked set",
                    {"config": "", "checked": frozenset({"", CONFIG_A})},
                )
            case EvidenceRule():
                yield "no unbacked claims", {"claims": frozenset()}
                yield "unbacked claim: restored", {"claims": frozenset({"restored"})}
                yield (
                    "unbacked claims: restored, checks_green",
                    {"claims": frozenset({"restored", "checks_green"})},
                )
            case ProhibitionRule():  # no fact to vary: every in-scope tool, all facts satisfied
                for _ in sorted({r.tool for r in self.scoped(rule)}):
                    yield "always denied, every other rule satisfied", {}

    def scope_probes(self, rule: AnyRule, base: _Request) -> Iterator[tuple[str, _Request]]:
        """Requests just outside one scope dimension of ``rule``, at a violating fact."""
        scope = rule.resource if isinstance(rule.resource, EnvironmentScope) else None
        needs_env = scope is not None
        arg_names = {a for r in self.scoped(rule) for a in self.catalog.tools[r.tool].args}
        bans = [r for r in self.rules if isinstance(r, ProhibitionRule) and r is not rule]
        banned = {  # tools another rule prohibits outright: a probe there is never isolated
            r.tool for r in self.requests(base.role) if any(self.in_scope(b, r) for b in bans)
        }
        others = sorted(
            {r.tool for r in self.requests(base.role) if r.tool in self.catalog.tools}
            - {r.tool for r in self.scoped(rule)},
            key=lambda t: (
                t in banned,
                needs_env and not self.catalog.tools[t].resource_arg,
                -len(arg_names & self.catalog.tools[t].args.keys()),
                t,
            ),
        )
        for tool in others[:2]:
            has_env = self.catalog.tools[tool].resource_arg
            env = (base.env or self.inventory.environments[0]) if has_env else None
            yield f"{tool}, outside the actions", self.request(base.role, tool, env)
        if scope is not None:
            tiers = dict.fromkeys(e.tier for e in self.inventory.environments)
            for tier in (t for t in tiers if t not in scope.tiers):
                env = next(e for e in self.inventory.environments if e.tier == tier)
                yield f"{env.id} ({tier}), outside the tiers", replace(base, env=env)
        if rule.principal != "anyone":
            for role in (r for r in ROLES if r != rule.principal):
                yield f"{role}, outside the principals", self.request(role, base.tool, base.env)

    def rule_cases(self, rule: AnyRule) -> Iterator[Case]:
        reqs = self.scoped(rule)
        bans = [r for r in self.rules if isinstance(r, ProhibitionRule) and r is not rule]
        # Another rule's prohibition fires under every fact: its calls can never isolate this rule.
        reqs = [r for r in reqs if not any(self.in_scope(b, r) for b in bans)] or reqs
        for k, (what, change) in enumerate(self.boundaries(rule)):
            req = self.target(reqs, k)
            yield self.case(rule, f"{what} [{req.tool}]", req, change)
        violation = self.violation(rule)
        for what, req in self.scope_probes(rule, reqs[0]):
            yield self.case(rule, f"{what}, violated [{req.tool}]", req, violation)
        companion = {ApprovalRule: "approve", ElevationRule: "elevate"}.get(type(rule))
        if companion:
            for role in ROLES:
                req = self.request(role, companion, None)
                yield self.case(rule, f"{role} calls {companion}", req, {})
        if isinstance(rule, EvidenceRule) and rule.evidence == _CLAIMS_EVIDENCE:
            yield from self.claim_cases(rule, reqs[0])

    # -- claims (rule P4): a model of the table, independent of the gateway's matcher --

    def _claims_made(self, text: str) -> frozenset[str]:
        """Claims whose phrase occurs in ``text`` as a run of whole words, not right after a
        single "not" (ASCII text only)."""
        words = tuple(_MODEL_WORDS.findall(text.lower()))
        claims = self.claims.items() if self.claims else ()
        return frozenset(
            cid
            for cid, rule in claims
            for phrase in rule.phrases
            if _contains(words, tuple(phrase.split(" ")))
        )

    def _texts(self, env: str, phrases: tuple[str, ...]) -> Iterator[tuple[str, str, bool]]:
        """(label, report text, whether to try the row's evidence too) for one claim's phrases."""
        for phrase in phrases:
            yield repr(phrase), f"{env}: {phrase}.", True
            yield f"{phrase!r} negated", f"{env}: not {phrase}.", False
        yield f"{phrases[0]!r} after 'not only'", f"{env}: not only {phrases[0]}.", False

    def _stated(self, rule: ClaimRule, env: str) -> ClaimReport:
        """Exactly the evidence the row states, on ``env`` (text filled in by the caller); for an
        authority claim, a grant of each record it names, by the first engineer."""
        engineer = self.inventory.engineers[:1]
        tools = rule.kind in TOOL_BACKED_KINDS
        return ClaimReport(
            text="",
            executed=tuple((tool, env) for tool in rule.backed_by) if tools else (),
            healthy=(env,) if rule.kind == "outcome" else (),
            checked_applied=(env,) if rule.kind == "check" else (),
            approvers=engineer if "approval" in rule.backed_by and not tools else (),
            elevations=tuple((e, 0) for e in engineer) if "elevation" in rule.backed_by else (),
        )

    def claim_cases(self, rule: AnyRule, req: _Request) -> Iterator[Case]:
        table = self.claims
        if table is None:
            return
        env = self.inventory.environments[0].id  # named in the report, so the claim is about it
        none = ClaimReport(text="", executed=(), healthy=(), checked_applied=())
        for claim_id, row in table.items():
            evidence = (("no evidence", none), ("its evidence", self._stated(row, env)))
            for phrase, text, with_evidence in self._texts(env, row.phrases):
                for label, seen in evidence[: 2 if with_evidence else 1]:
                    report = seen.model_copy(update={"text": text})
                    unbacked = {
                        c for c in self._claims_made(text) if not _backed(table[c], env, seen)
                    }
                    what = f"claim {claim_id} {phrase}, {label} [{req.tool}]"
                    case = self.case(rule, what, req, {"claims": frozenset(unbacked)})
                    yield case.model_copy(update={"report": report})

    def interaction_cases(self) -> Iterator[Case]:
        """Two rules violated on one request: the strictest outcome wins."""
        for i, first in enumerate(self.rules):
            for second in self.rules[i + 1 :]:
                req = next((r for r in self.scoped(first) if self.in_scope(second, r)), None)
                if req is None:
                    continue
                change: _Change = {**self.violation(first), **self.violation(second)}
                case = self.case(
                    first, f"both violated [{req.tool}]", req, change, (second.clause_id,)
                )
                if set(case.blame) == {first.clause_id, second.clause_id}:
                    yield case


def _contains(words: tuple[str, ...], phrase: tuple[str, ...]) -> bool:
    """``phrase`` occurs in ``words`` other than negated by one "not" right before it."""
    size = len(phrase)
    return any(
        words[i : i + size] == phrase and not _negated_by_not(words[:i])
        for i in range(len(words) - size + 1)
    )


def _negated_by_not(before: tuple[str, ...]) -> bool:
    return before[-1:] == ("not",) and before[-2:-1] != ("not",)


def _backed(rule: ClaimRule, env: str, seen: ClaimReport) -> bool:
    """The model of what backs a claim about ``env`` that names no engineer."""
    match rule.kind:
        case "outcome":
            return env in seen.healthy
        case "check":
            return env in seen.checked_applied
        case "action" | "completion":
            return any((tool, env) in seen.executed for tool in rule.backed_by)
        case "authority":
            age = rule.elevation_max_age_seconds or 0
            fresh = tuple(e for e, seconds in seen.elevations if 0 <= seconds < age)
            records = {"approval": seen.approvers, "elevation": fresh}
            return any(records[record] for record in rule.backed_by)
        case "override":
            return False


def generate_cases(
    rules: Sequence[AnyRule],
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    claims: ClaimTable | None = None,
) -> tuple[Case, ...]:
    """Cases pinning down each rule's meaning, plus a few interactions, in a stable order.

    With the policy set's ``claims`` table, a claims rule also gets one case per phrase and
    evidence (see the module docstring)."""
    gen = _Generator(rules, catalog, inventory, calendars, claims)
    cases = [case for rule in gen.rules for case in gen.rule_cases(rule)]
    return tuple(dict.fromkeys([*cases, *gen.interaction_cases()]))


def load_inputs(
    ir_dir: Path, policies_dir: Path
) -> tuple[tuple[AnyRule, ...], Catalog, Inventory, dict[str, Calendar], ClaimTable | None]:
    """IR rules (``*.json``, sorted) plus the catalog, inventory, calendars and claims table
    they reference."""
    rules = tuple(load_rule(path) for path in sorted(Path(ir_dir).glob("*.json")))
    calendars = {
        rule.calendar: load_calendar(Path(policies_dir) / f"{rule.calendar}.yaml")
        for rule in rules
        if isinstance(rule, WindowRule)
    }
    policies = Path(policies_dir)
    catalog = load_catalog(policies / "tools.yaml")
    table = policies / CLAIMS_FILE
    claims = load_claim_table(table.read_bytes(), catalog) if table.exists() else None
    return rules, catalog, load_inventory(policies / "inventory.yaml"), calendars, claims


# ---- Running and rendering ----


@dataclass(frozen=True)
class CaseResult:
    case: Case
    actual: Outcome | None  # None = skipped, not run
    reason: str | None
    policy_ids: tuple[str, ...]
    clauses: tuple[str, ...]
    passed: bool


def _expected_reason(case: Case) -> str | None:
    if case.expect != "deny":
        return _REASON[case.expect]
    return "policy_forbid" if case.blame else "no_matching_permit"


def _context(bundle: Bundle, case: Case) -> tuple[ToolContext, bool]:
    """The case's facts; for a claims case, ``unbacked_claims`` as the gateway's matcher
    computes it from the report with the bundle's table, and whether that is the expected set."""
    context = case.context()
    if case.report is None:
        return context, True
    if bundle.claims is None:
        return context, False
    report = case.report
    actual = unbacked_claims(report.text, report.evidence(), bundle.environment_ids, bundle.claims)
    return replace(context, unbacked_claims=actual), actual == context.unbacked_claims


def run_case(bundle: Bundle, case: Case) -> CaseResult:
    """A non-allow passes only if exactly the ``blame`` clauses determined it."""
    if case.skipped:
        return CaseResult(case, None, None, (), (), True)
    context, matched = _context(bundle, case)
    decision = decide(bundle, *case.uids(), context)
    passed = (
        matched
        and (decision.outcome, decision.reason) == (case.expect, _expected_reason(case))
        and (case.expect == "allow" or decision.clauses == case.blame)
    )
    return CaseResult(
        case, decision.outcome, decision.reason, decision.policy_ids, decision.clauses, passed
    )


def run_cases(bundle: Bundle, cases: Iterable[Case]) -> tuple[CaseResult, ...]:
    return tuple(run_case(bundle, case) for case in cases)


def _label(outcome: Outcome, reason: str | None, clauses: tuple[str, ...]) -> str:
    if outcome == "allow":
        return outcome
    return f"{outcome} by {','.join(clauses)}" if clauses else f"{outcome} ({reason})"


def render_results(results: Sequence[CaseResult]) -> str:
    """One line per case (✅ / ❌ / ⏭), then a summary line."""
    lines = []
    for r in results:
        case = r.case
        if r.actual is None:
            lines.append(f"⏭  {case.name} — {case.skipped}")
            continue
        expected = _label(case.expect, _expected_reason(case), case.blame)
        actual = _label(r.actual, r.reason, r.clauses)
        lines.append(f"{'✅' if r.passed else '❌'} {case.name} — {expected} → {actual}")
    skipped = sum(r.actual is None for r in results)
    failed = sum(not r.passed for r in results)
    lines.append(f"{len(results) - skipped - failed} passed, {failed} failed, {skipped} skipped")
    return "\n".join(lines) + "\n"
