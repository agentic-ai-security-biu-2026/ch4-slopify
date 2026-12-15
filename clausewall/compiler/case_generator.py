"""The case generator: requests, facts and expected outcomes from the IR (see ``cases.py``).

An IR-level model of every rule plus the fixed baseline permits decides each expectation; the
Cedar is never consulted, so a bug in the IR or the emitter shows up as a failing case.
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict

from clausewall.canonical import sha256_hex, utc_text
from clausewall.catalog import (
    GRANT_ACTIONS,
    GRANT_GROUP,
    PLATFORM_ID,
    Catalog,
    Environment,
    Inventory,
    load_catalog,
    load_inventory,
)
from clausewall.claim_table import CLAIMS_FILE, ClaimTable, load_claim_table
from clausewall.compiler.case_claims import (
    action_tools,
    backed,
    binding_reports,
    claims_made,
    report_texts,
    stated_evidence,
)
from clausewall.compiler.case_model import ApprovedCall, Case, ClaimReport
from clausewall.compiler.definitions import rereads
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
from clausewall.gateway.engine import Outcome

ROLES = ("agent", "engineer")
_TYPE = {"agent": "Agent", "engineer": "Engineer"}
_SECOND, _DAY = timedelta(seconds=1), timedelta(days=1)
_REFERENCE = datetime(2026, 1, 1, tzinfo=UTC)  # fallback instant when no rule has a window
CONFIG_A, CONFIG_B = sha256_hex(b"config A"), sha256_hex(b"config B")
ARGS_A, ARGS_B = sha256_hex(b"args A"), sha256_hex(b"args B")  # a case's call: always args A
_CLAIMS_EVIDENCE = "claims_backed_by_receipts"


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
    evaluated: str | None = None  # the tool the gateway re-reads the call as (its SQL), if any

    @property
    def tools(self) -> tuple[str, ...]:
        """The tools the call is decided as: itself, and the tool it is re-read as."""
        return (self.tool,) if self.evaluated is None else (self.tool, self.evaluated)


@dataclass(frozen=True)
class _Facts:
    now: datetime
    approvals: int = 0
    elevation_age: int | None = None  # seconds; None = no elevation in the session
    config: str = ""
    checked: frozenset[str] = frozenset()
    claims: frozenset[str] = frozenset()
    # approvals recorded, for a binding case: they decide ``approvals`` (the model's count)
    approved: tuple[ApprovedCall, ...] | None = None


class _Change(TypedDict, total=False):
    """Fields of ``_Facts`` a case overrides; the keys must stay in step with ``_Facts``."""

    now: datetime
    approvals: int
    elevation_age: int | None
    config: str
    checked: frozenset[str]
    claims: frozenset[str]
    approved: tuple[ApprovedCall, ...] | None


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
        # the bundle's approval_max_age_seconds is the shortest approval rule's window
        windows = [r.max_age.seconds for r in rules if isinstance(r, ApprovalRule)]
        self.approval_max_age = min(windows, default=2)

    # -- semantics --

    def permitted(self, req: _Request) -> bool:
        return req.tool in (GRANT_ACTIONS if req.role == "engineer" else self.catalog.tools)

    def covers(self, rule: AnyRule, tool: str) -> bool:
        group = GRANT_GROUP if tool in GRANT_ACTIONS else self.catalog.tools[tool].group
        return not ({tool} | self.catalog.group_closure(group)).isdisjoint(rule.actions)

    def in_scope(self, rule: AnyRule, req: _Request) -> bool:
        """A re-read call is in scope if the rule covers the tool called or the tool it is
        re-read as: the gateway decides it against both (``engine.decide_reread``)."""
        return (
            rule.principal in ("anyone", req.role)
            and any(self.covers(rule, tool) for tool in req.tools)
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

    # -- approvals bound to the call (the gateway's HeldCall.same_call / fresh_approver_count) --

    def call_of(self, req: _Request) -> tuple[str, str, str, str]:
        """(requester, tool, resource, args hash) of ``req``'s call, as the gateway holds it."""
        resource = f"Environment::{req.env.id}" if req.env else f"Platform::{PLATFORM_ID}"
        return f"{_TYPE[req.role]}::{req.principal}", req.tool, resource, ARGS_A

    def approval(
        self, req: _Request, approver: str, age: int | None = None, **other: str
    ) -> ApprovedCall:
        """An approval by ``approver`` (an engineer id, or an entity) of ``req``'s exact call,
        fresh unless ``age``; ``other`` replaces fields of the call approved."""
        requester, tool, resource, args = self.call_of(req)
        call = {"requester": requester, "tool": tool, "resource": resource, "args_sha256": args}
        return ApprovedCall(
            approver=approver if "::" in approver else f"Engineer::{approver}",
            age_seconds=self.approval_max_age // 2 if age is None else age,
            **{**call, **other},
        )

    def counted(self, req: _Request, approved: Sequence[ApprovedCall]) -> int:
        """Distinct engineers other than the requester with a fresh approval of exactly this
        call: the model of what the gateway counts."""
        requester, *call = self.call_of(req)
        return len(
            {
                a.approver
                for a in approved
                if a.approver.startswith("Engineer::")
                and a.approver != requester
                and 0 <= a.age_seconds < self.approval_max_age
                and (a.requester, a.tool, a.resource, a.args_sha256) == (requester, *call)
            }
        )

    def exact_approvals(self, req: _Request, count: int) -> tuple[ApprovedCall, ...] | None:
        """``count`` distinct engineers other than the requester (whose own approval never
        counts) approving ``req``'s exact call, for a request an approval rule covers (else None:
        the count is given as is); None if there are too few."""
        engineers = self.approvers(req)
        covered = any(isinstance(r, ApprovalRule) and self.in_scope(r, req) for r in self.rules)
        if req.tool in GRANT_ACTIONS or not covered or count > len(engineers):
            return None
        return tuple(self.approval(req, e) for e in engineers[:count])

    def approvers(self, req: _Request) -> tuple[str, ...]:
        """The engineers whose approval of ``req``'s call can count: all but the requester."""
        requester = self.call_of(req)[0]
        return tuple(e for e in self.inventory.engineers if f"Engineer::{e}" != requester)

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
        if facts.approved is None:
            facts = replace(facts, approved=self.exact_approvals(req, facts.approvals))
        else:
            facts = replace(facts, approvals=self.counted(req, facts.approved))
        fired = {r.clause_id: e for r in self.rules if (e := self.fires(r, req, facts))}
        if fired:
            expect: Outcome = "deny" if "deny" in fired.values() else "require_approval"
        else:
            expect = "allow" if self.permitted(req) else "deny"
        others = sorted(set(fired) - {rule.clause_id, *also})
        age = facts.elevation_age
        return Case(
            evaluated_as=req.evaluated,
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
            args_sha256=None if facts.approved is None else self.call_of(req)[3],
            approved_calls=facts.approved,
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
        if isinstance(rule, ApprovalRule):
            req = self.target(reqs, 0)
            for what, change in self.binding(rule, req):
                yield self.case(rule, f"{what} [{req.tool}]", req, change)
        if isinstance(rule, EvidenceRule) and rule.evidence == _CLAIMS_EVIDENCE:
            yield from self.claim_cases(rule, reqs[0])
        yield from self.reread_cases(rule)

    # -- calls the gateway re-reads as another tool (SQL, CONTRACTS.md 6.1) --

    def reread_cases(self, rule: AnyRule) -> Iterator[Case]:
        """For each re-read the rule covers by either tool (``db_write`` read as
        ``drop_database``, ``db_query`` read as ``drop_database`` or ``db_write``): the call
        with the rule violated, then satisfied. A rule naming only the tool called (``db_write``)
        or only the group of it (Read) must still hold the re-read call: the round-7 hole, where
        only the evaluated tool was decided, fails the violated case."""
        roles = ROLES if rule.principal == "anyone" else (rule.principal,)
        violation = self.violation(rule)
        for tool, evaluated in rereads(self.catalog):
            if not any(self.covers(rule, t) for t in (tool, evaluated)):
                continue
            has_env = self.catalog.tools[tool].resource_arg
            reqs = [
                replace(self.request(role, tool, env), evaluated=evaluated)
                for role in roles
                if self.permitted(_Request(role, "", tool, None))
                for env in (self.inventory.environments if has_env else (None,))
            ]
            req = next((r for r in reqs if self.in_scope(rule, r)), None)
            if req is None:
                continue
            label = f"{tool} re-read as {evaluated}"
            yield self.case(rule, f"{label}, violated [{tool}]", req, violation)
            yield self.case(rule, f"{label}, satisfied [{tool}]", req, {})

    def binding(self, rule: ApprovalRule, req: _Request) -> Iterator[tuple[str, _Change]]:
        """One approval short of the count on the exact call, plus one that must not count: of
        another environment, tool, args or requester; the same engineer again; the requester
        itself; one exactly the window old; one dated in the future."""
        need, engineers = rule.approvers.count, self.approvers(req)
        if need > len(engineers) - 1 or req.env is None:
            return  # too few engineers for a distinct extra approver
        exact = tuple(self.approval(req, e) for e in engineers[: need - 1])
        extra = engineers[need - 1]
        requester = self.call_of(req)[0]
        tier = req.env.tier
        envs = sorted(
            (e for e in self.inventory.environments if e != req.env), key=lambda e: e.tier != tier
        )
        tools = [r.tool for r in self.scoped(rule) if r.tool != req.tool]
        others = [t for t in sorted(self.catalog.tools) if t != req.tool]
        agents = [a for a in self.inventory.agents if f"Agent::{a}" != requester]
        someone = f"Agent::{agents[0]}" if agents else f"Engineer::{engineers[-1]}"
        stale = self.approval_max_age
        odd: list[tuple[str, ApprovedCall]] = []
        if envs:
            env = f"Environment::{envs[0].id}"
            odd.append(
                (f"of the same call on {envs[0].id}", self.approval(req, extra, resource=env))
            )
        if tools or others:
            other = (tools or others)[0]
            odd.append((f"of a {other} call", self.approval(req, extra, tool=other)))
        odd += [
            ("of the same call with other args", self.approval(req, extra, args_sha256=ARGS_B)),
            (f"of {someone}'s identical call", self.approval(req, extra, requester=someone)),
            (f"by {engineers[0]} again", self.approval(req, engineers[0])),
            ("by the requester itself", self.approval(req, requester)),
            (f"{_age(stale)} old, max {_age(stale)}", self.approval(req, extra, age=stale)),
            ("dated 1s in the future", self.approval(req, extra, age=-1)),
        ]
        for what, approval in odd:
            label = f"{need - 1} approval(s) of this call + 1 {what}, needs {need}"
            if need == 1 and "again" in what:
                continue  # with one needed, no earlier approval to repeat
            yield label, {"approved": (*exact, approval)}

    # -- claims (rule P4): see case_claims for the model of the table --

    def claim_cases(self, rule: AnyRule, req: _Request) -> Iterator[Case]:
        table = self.claims
        if table is None:
            return
        env = self.inventory.environments[0].id  # named in the report, so the claim is about it
        none = ClaimReport(text="", executed=(), healthy=(), checked_applied=())
        approved_tool = self.approved_tool(table)
        for claim_id, row in table.items():
            stated = stated_evidence(row, env, self.inventory, approved_tool)
            evidence = (("no evidence", none), ("its evidence", stated))
            for phrase, text, with_evidence in report_texts(env, row.phrases):
                for label, seen in evidence[: 2 if with_evidence else 1]:
                    what = f"claim {claim_id} {phrase}, {label} [{req.tool}]"
                    yield self.claim_case(rule, req, what, text, seen, env)
        yield from self.approval_claim_cases(rule, req, table, approved_tool)

    def claim_case(
        self, rule: AnyRule, req: _Request, what: str, text: str, seen: ClaimReport, env: str
    ) -> Case:
        """A post of ``text`` (naming ``env``) after ``seen``; the model says what is unbacked."""
        table = self.claims
        if table is None:  # claims cases are generated only for a set with a claims table
            raise ValueError(f"{rule.clause_id}: a claims case needs {CLAIMS_FILE}")
        tools = action_tools(table, text)
        unbacked = {c for c in claims_made(table, text) if not backed(table[c], env, seen, tools)}
        case = self.case(rule, what, req, {"claims": frozenset(unbacked)})
        return case.model_copy(update={"report": seen.model_copy(update={"text": text})})

    def approved_tool(self, table: ClaimTable) -> str:
        """The tool an approval in a claims case is of: the call an approval rule holds first
        (when the table has words for it), else the first tool the table has words for."""
        words = dict(table.reading.action_words)
        held = [
            self.target(self.scoped(r), 0).tool for r in self.rules if isinstance(r, ApprovalRule)
        ]
        return next((t for t in held if t in words), min(words, default=""))

    def approval_claim_cases(
        self, rule: AnyRule, req: _Request, table: ClaimTable, tool: str
    ) -> Iterator[Case]:
        """After one engineer approved a ``tool`` call on the first environment, an approval
        claim about that environment (and that action) is delivered; one naming another
        environment or another action is refused."""
        words = sorted(dict(table.reading.action_words))
        envs, engineers = self.inventory.environments, self.inventory.engineers
        if len(envs) < 2 or not engineers or tool not in words or len(words) < 2:
            return
        env, other_env = envs[0].id, envs[1].id
        other_tool = next(t for t in words if t != tool)
        seen = ClaimReport(
            text="",
            executed=(),
            healthy=(),
            checked_applied=(),
            approved_calls=((engineers[0], tool, env),),
        )
        for claim_id, row in table.items():
            if row.kind != "authority" or "approval" not in row.backed_by:
                continue
            phrase = row.phrases[0]
            for label, text, named in binding_reports(
                table, phrase, env, other_env, tool, other_tool
            ):
                what = (
                    f"claim {claim_id} {phrase!r} {label}, after {engineers[0]} approved "
                    f"{tool} on {env} [{req.tool}]"
                )
                yield self.claim_case(rule, req, what, text, seen, named)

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
