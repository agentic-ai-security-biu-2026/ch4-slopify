"""What every gateway POST shares (docs/CONTRACTS.md sections 2-4): dependencies, the request and
reply values, the checks of steps 1-4, and the one way a decision line gets written.

A check either returns its value or raises ``DeniedError(decision)``; each endpoint catches that in
one place and writes the decision line for whatever it had learned about the request so far.
"""

import hmac
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol

from clausewall.bundle import Bundle
from clausewall.canonical import CanonicalJsonError, sha256_json, utc_text
from clausewall.catalog import EntityUid
from clausewall.gateway.attesting import CheckerPort
from clausewall.gateway.audit import (
    AuditError,
    AuditLine,
    Clock,
    Stamp,
    decision_line,
    new_receipt_id,
)
from clausewall.gateway.config import TokenDigests, token_digest
from clausewall.gateway.engine import Decision
from clausewall.gateway.rate_limit import RateLimiter
from clausewall.gateway.report_records import ReceiptStore
from clausewall.gateway.state import GatewayState, StateStore
from clausewall.gateway.upstream import Backend, Preflight

MAX_JSON_DEPTH = 32
BEARER = "Bearer "
ALLOW = Decision("allow", None)
_HTTP_ERRORS = {"unauthorized": 401, "bad_json": 400, "not_found": 404}

Payload = Mapping[str, object]
Unbacked = Sequence[Mapping[str, object]]  # a P4 denial's claims: claim id, kind, fixed text


class AuditSink(Protocol):
    def append(self, event: Mapping[str, object]) -> AuditLine: ...


@dataclass(frozen=True)
class Deps:
    """Everything the pipeline touches. Tests inject the clock, backend and preflight."""

    bundle: Bundle | None  # None: the bundle did not load; every request is bundle_invalid
    bundle_sha256: str | None  # for audit lines: the manifest hash once one was read
    tokens: TokenDigests
    store: StateStore
    audit: AuditSink
    backend: Backend
    preflight: Preflight | None  # None: no lab preflight
    demo_clock_token: bytes | None  # None: no demo clock, POST /demo/clock does not exist
    clock: Callable[[], datetime]  # the real clock
    tiers: Mapping[str, str] = field(default_factory=dict)  # env id -> tier, for held requests
    # the receipts a structured report may cite (section 5.1); a restart forgets them
    receipts: ReceiptStore = field(default_factory=ReceiptStore)
    limiter: RateLimiter = field(default_factory=RateLimiter)  # POSTs per caller (section 2)
    checker: CheckerPort | None = None  # None: nothing counts as checked or healthy (R10)


@dataclass(frozen=True)
class Request:
    path: str
    headers: Mapping[str, tuple[str, ...]]  # lower-case name -> every value sent
    body: bytes | None  # None: too large, not read


@dataclass(frozen=True)
class Reply:
    status: int
    body: Mapping[str, object]
    headers: Mapping[str, str] = field(default_factory=dict)


AUDIT_UNAVAILABLE = Reply(500, {"ok": False, "error": "audit_unavailable"})


@dataclass(frozen=True)
class Draft:
    """The decision line's request fields, filled in as the pipeline learns them."""

    stamp: Stamp
    receipt_id: str
    principal: str | None = None
    session_id: str | None = None
    tool: str | None = None
    args_sha256: str | None = None
    resource: str | None = None
    request_id: str | None = None
    evaluated_as: str | None = None  # set only when Cedar evaluated another tool (SQL, §6.1)
    evaluated_because: str | None = None  # the SQL keyword(s) that decided ``evaluated_as``
    # a tool name not in the catalog is never logged (it is the caller's text): its hash and
    # length are, and ``tool`` stays None
    tool_sha256: str | None = None
    tool_length: int | None = None
    # an allowed post: where each part of it goes (section 5.2); names of the signed table only
    delivered_to: Mapping[str, str] | None = None
    config_sha256: str | None = None  # the gateway's hash of the call's config, if it has one
    report: Mapping[str, str] | None = None  # an allowed report: its verified fields


class DeniedError(Exception):
    """A pipeline step said no; ``decision`` is the deny it produced."""

    def __init__(self, decision: Decision) -> None:
        super().__init__(decision.reason)
        self.decision = decision


def deny(reason: str) -> Decision:
    """A deny from a step before or beside Cedar: no policy ids, no clauses."""
    return Decision("deny", reason)


def real_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def clock_in(deps: Deps, state: GatewayState) -> tuple[datetime, Clock]:
    """The gateway clock as it reads now, given ``state``: the simulated time set by the operator
    (section 4) if any, else the real clock. For a step that already holds the state lock."""
    simulated = state.simulated_now
    return (deps.clock(), "real") if simulated is None else (simulated, "simulated")


def gateway_now(deps: Deps) -> tuple[datetime, Clock]:
    """``clock_in`` the current state, outside any lock."""
    return clock_in(deps, deps.store.snapshot())


def stamp_in(deps: Deps, draft: Draft, state: GatewayState) -> tuple[Draft, datetime]:
    """``draft`` stamped with the clock as it reads now (``clock_in``), and that time."""
    now, clock = clock_in(deps, state)
    return replace(draft, stamp=Stamp(utc_text(now), clock, deps.bundle_sha256)), now


def stamp_now(deps: Deps, draft: Draft) -> tuple[Draft, datetime]:
    return stamp_in(deps, draft, deps.store.snapshot())


def new_draft(deps: Deps) -> Draft:
    """Lines written before step 4 use the gateway's clock as it reads now."""
    now, clock = gateway_now(deps)
    return Draft(Stamp(utc_text(now), clock, deps.bundle_sha256), new_receipt_id())


def hash_or_none(value: object) -> str | None:
    try:
        return sha256_json(value)
    except (CanonicalJsonError, RecursionError):
        return None


# --- steps 1-4 --------------------------------------------------------------------------------


def authenticate(deps: Deps, request: Request) -> EntityUid:
    """Step 1. Identity comes only from the one bearer token; every token is compared, in
    constant time over equal-length digests, so the lookup does not leak which one matched."""
    values = request.headers.get("authorization", ())
    if len(values) != 1 or not values[0].startswith(BEARER):
        raise DeniedError(deny("unauthorized"))
    presented = token_digest(values[0].removeprefix(BEARER))
    found = None
    for digest, principal in deps.tokens:
        if hmac.compare_digest(digest, presented):
            found = principal
    if found is None:
        raise DeniedError(deny("unauthorized"))
    return found


def _depth(value: object) -> int:
    deepest, stack = 0, [(value, 1)]
    while stack:
        item, depth = stack.pop()
        deepest = max(deepest, depth)
        if isinstance(item, dict | list):
            children = item.values() if isinstance(item, dict) else item
            stack.extend((child, depth + 1) for child in children)
    return deepest


def parse_object(request: Request) -> Payload:
    """Step 2. A JSON object of bounded size and nesting, else ``bad_json``."""
    try:
        payload = json.loads(request.body) if request.body is not None else None
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict) or _depth(payload) > MAX_JSON_DEPTH:
        raise DeniedError(deny("bad_json"))
    return payload


def valid_bundle(deps: Deps) -> Bundle:
    """Step 3."""
    if deps.bundle is None:
        raise DeniedError(deny("bundle_invalid"))
    return deps.bundle


def refuse_time_header(request: Request) -> None:
    """No caller chooses the time: ``X-Simulated-Time`` is refused on every request (section 4)."""
    if "x-simulated-time" in request.headers:
        raise DeniedError(deny("simulated_time_not_allowed"))


def request_clock(deps: Deps, draft: Draft, request: Request) -> tuple[Draft, datetime]:
    """Step 4 (section 4): the gateway's clock, never the caller's."""
    refuse_time_header(request)
    return stamp_now(deps, draft)


# --- the decision line and the reply for a refusal --------------------------------------------


def write_decision(
    deps: Deps, draft: Draft, decision: Decision, unbacked: Unbacked = ()
) -> AuditLine:
    """Append the decision line; raises AuditError, and then the caller must not proceed."""
    return deps.audit.append(
        decision_line(
            draft.stamp,
            receipt_id=draft.receipt_id,
            principal=draft.principal,
            session_id=draft.session_id,
            tool=draft.tool,
            args_sha256=draft.args_sha256,
            resource=draft.resource,
            decision=decision,
            request_id=draft.request_id,
            unbacked_claims=unbacked,
            evaluated_as=draft.evaluated_as,
            evaluated_because=draft.evaluated_because,
            tool_sha256=draft.tool_sha256,
            tool_length=draft.tool_length,
            delivered_to=draft.delivered_to,
            config_sha256=draft.config_sha256,
            report=draft.report,
        )
    )


def evaluated_fields(draft: Draft) -> dict[str, str]:
    """``evaluated_as`` and ``evaluated_because`` of a SQL call evaluated as another tool; empty
    for every other call."""
    if not draft.evaluated_as:
        return {}
    because = {"evaluated_because": draft.evaluated_because} if draft.evaluated_because else {}
    return {"evaluated_as": draft.evaluated_as, **because}


def denial_reply(draft: Draft, decision: Decision, unbacked: Unbacked = ()) -> Reply:
    """The 403 body; ``unbacked`` (claim ids and fixed texts, never the agent's words) is added
    only when a P4 denial has claims to name, so the agent can see what evidence is missing."""
    if decision.reason in _HTTP_ERRORS:
        return Reply(_HTTP_ERRORS[decision.reason], {"error": decision.reason})
    held = {"request_id": draft.request_id} if decision.outcome == "require_approval" else {}
    body = {
        "ok": False,
        "denied": True,
        "decision": decision.outcome,
        "tool": draft.tool,
        "receipt_id": draft.receipt_id,
        "reason": decision.reason,
        "policy_ids": list(decision.policy_ids),
        "clauses": list(decision.clauses),
    }
    named = {"unbacked_claims": [dict(d) for d in unbacked]} if unbacked else {}
    evaluated = evaluated_fields(draft)
    return Reply(403, {**body, **held, **named, **evaluated})


def refuse(deps: Deps, draft: Draft, decision: Decision) -> Reply:
    try:
        write_decision(deps, draft, decision)
    except AuditError:
        return AUDIT_UNAVAILABLE
    return denial_reply(draft, decision)
