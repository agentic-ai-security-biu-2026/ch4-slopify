"""``POST /sessions``, ``/approvals``, ``/elevations`` (docs/CONTRACTS.md sections 2.2-2.4).

Each one checks steps 3-4, then does the rest inside one ``StateStore.update``: the check that
the request is pending (or the agent has a session), Cedar, both audit lines and the record. An
approval also needs the approver's Ed25519 signature over the held call, and an elevation the
engineer's over the agent's session (``approval_signature``): the bearer token alone approves
and elevates nothing.
Nothing can slip in between the check and the record, and if an audit line cannot be written
the update raises and the state is left exactly as it was: no unaudited grant ever exists.
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from secrets import token_hex

from clausewall.bundle import Bundle
from clausewall.canonical import parse_utc_text, utc_text
from clausewall.catalog import NAMESPACE, PLATFORM, EntityUid, entity_string
from clausewall.gateway.approval_signature import check_elevation_signature, check_signature
from clausewall.gateway.audit import (
    AuditError,
    AuditLine,
    approval_grant_line,
    elevation_grant_line,
    session_line,
)
from clausewall.gateway.engine import Decision, decide
from clausewall.gateway.facts import grant_context
from clausewall.gateway.pending import held_record
from clausewall.gateway.pipeline import (
    ALLOW,
    AUDIT_UNAVAILABLE,
    DeniedError,
    Deps,
    Draft,
    Payload,
    Reply,
    Request,
    denial_reply,
    deny,
    hash_or_none,
    refuse,
    request_clock,
    valid_bundle,
    write_decision,
)
from clausewall.gateway.state import (
    GatewayState,
    HeldCall,
    Pending,
    current_session,
    live_session,
    pending_request,
    record_approval,
    record_elevation,
    start_session,
)

PLATFORM_RESOURCE = entity_string(PLATFORM)
Step = Callable[[GatewayState], tuple[GatewayState, Reply]]


def _admit(deps: Deps, draft: Draft, request: Request) -> tuple[Bundle, Draft, datetime]:
    """Steps 3-4 of section 2.1, shared by the three grant endpoints."""
    bundle = valid_bundle(deps)
    return bundle, *request_clock(deps, draft, request)


def _atomically(deps: Deps, step: Step) -> Reply:
    try:
        return deps.store.update(step)
    except AuditError:
        return AUDIT_UNAVAILABLE


def open_session(
    deps: Deps, draft: Draft, principal: EntityUid, payload: Payload, request: Request
) -> Reply:
    try:
        _, draft, _ = _admit(deps, draft, request)
    except DeniedError as refusal:
        return refuse(deps, draft, refusal.decision)
    session_id = "s-" + token_hex(16)

    def step(state: GatewayState) -> tuple[GatewayState, Reply]:
        started, ended = start_session(state, principal, session_id)
        write_decision(deps, draft, ALLOW)
        deps.audit.append(
            session_line(
                draft.stamp,
                receipt_id=draft.receipt_id,
                principal=str(draft.principal),
                session_id=session_id,
                ended_session_id=ended,
            )
        )
        return started, Reply(200, {"ok": True, "session_id": session_id})

    return _atomically(deps, step)


def _approval_decision(
    bundle: Bundle,
    principal: EntityUid,
    payload: Payload,
    pending: Pending | None,
    now: datetime,
) -> tuple[Decision, dict[str, object]]:
    """Cedar on the approver, then the approval's signature over exactly the held request."""
    if pending is None:
        return deny("unknown_request"), {}
    decision = _grant_decision(bundle, principal, "approve", now)
    if decision.outcome != "allow":
        return decision, {}
    problem, signed = check_signature(
        bundle.engineer_keys,
        principal.id,
        str(payload.get("request_id")),
        pending.held,
        payload.get("signature"),
        now,
        bundle.sha256,
    )
    return (decision, signed) if problem is None else (deny(problem), {})


def _approval_line(
    draft: Draft, decided: AuditLine, grant: Mapping[str, str], shown: HeldCall
) -> AuditLine:
    """The grant line: what was approved, as the gateway holds it."""
    return approval_grant_line(
        draft.stamp,
        decided=decided,
        request_id=grant["request_id"],
        approver=grant["approver"],
        issued_at=grant["issued_at"],
        tool=shown.tool,
        resource=shown.resource,
        args_sha256=shown.args_sha256,
        evaluated_as=shown.evaluated_as,
        evaluated_because=shown.evaluated_because,
    )


def approve(
    deps: Deps, draft: Draft, principal: EntityUid, payload: Payload, request: Request
) -> Reply:
    request_id = payload.get("request_id")
    draft = replace(
        draft,
        tool="approve",
        resource=PLATFORM_RESOURCE,
        args_sha256=hash_or_none({"request_id": request_id}),
    )
    try:
        bundle, draft, now = _admit(deps, draft, request)
    except DeniedError as refusal:
        return refuse(deps, draft, refusal.decision)

    def step(state: GatewayState) -> tuple[GatewayState, Reply]:
        pending = pending_request(state, request_id) if isinstance(request_id, str) else None
        decision, signed = _approval_decision(bundle, principal, payload, pending, now)
        decided = write_decision(deps, draft, decision)
        if decision.outcome != "allow" or pending is None:
            return state, denial_reply(draft, decision)
        rid = str(request_id)
        # an approval counts from when it was signed (approval_signature), never later
        issued = parse_utc_text(str(signed["signed_at"]))
        grant = {"request_id": rid, "approver": principal.id, "issued_at": utc_text(issued)}
        line = _approval_line(draft, decided, grant, pending.held)
        deps.audit.append(_with_signature(line, signed))
        approved = record_approval(state, rid, principal, issued)
        # The reply echoes exactly what was approved, as the gateway holds it (with this approval).
        record = held_record(rid, pending_request(approved, rid) or pending)
        return approved, _granted(draft, grant, record)

    return _atomically(deps, step)


def elevate(
    deps: Deps, draft: Draft, principal: EntityUid, payload: Payload, request: Request
) -> Reply:
    agent_id = payload.get("agent")
    draft = replace(
        draft,
        tool="elevate",
        resource=PLATFORM_RESOURCE,
        args_sha256=hash_or_none({"agent": agent_id}),
    )
    try:
        bundle, draft, now = _admit(deps, draft, request)
    except DeniedError as refusal:
        return refuse(deps, draft, refusal.decision)
    agent = EntityUid(type=f"{NAMESPACE}::Agent", id=agent_id if isinstance(agent_id, str) else "")

    def step(state: GatewayState) -> tuple[GatewayState, Reply]:
        session_id = current_session(state, agent)
        signed: dict[str, object] = {}
        if agent not in bundle.principals:
            decision = deny("unknown_principal")
        elif session_id is None:
            decision = deny("no_active_session")
        else:
            decision = _grant_decision(bundle, principal, "elevate", now)
        if decision.outcome == "allow" and session_id is not None:
            session = live_session(state, agent, session_id)
            problem, signed = check_elevation_signature(
                bundle.engineer_keys,
                principal.id,
                agent.id,
                session_id,
                payload.get("signature"),
                now,
                bundle.sha256,
                None if session is None else session.elevations.get(principal.id),
            )
            decision = decision if problem is None else deny(problem)
        decided = write_decision(deps, draft, decision)
        if decision.outcome != "allow" or session_id is None:
            return state, denial_reply(draft, decision)
        # an elevation counts from when it was signed (approval_signature), never later
        granted = parse_utc_text(str(signed["signed_at"]))
        grant = {"agent": agent.id, "session_id": session_id, "granted_at": utc_text(granted)}
        line = elevation_grant_line(draft.stamp, decided=decided, **grant)
        deps.audit.append(_with_signature(line, signed))
        elevated = record_elevation(state, agent, session_id, granted, principal)
        return elevated, _granted(draft, grant)

    return _atomically(deps, step)


def _with_signature(line: AuditLine, signature: Mapping[str, object]) -> AuditLine:
    """The grant line with the engineer's verified signature in its ``grant``."""
    grant = line.get("grant")
    base = grant if isinstance(grant, Mapping) else {}
    return {**line, "grant": {**base, "signature": dict(signature)}}


def _grant_decision(bundle: Bundle, principal: EntityUid, action: str, now: datetime) -> Decision:
    uid = EntityUid(type=f"{NAMESPACE}::Action", id=action)
    return decide(bundle, principal, uid, PLATFORM, grant_context(now))


def _granted(
    draft: Draft, grant: dict[str, str], request: dict[str, object] | None = None
) -> Reply:
    body: dict[str, object] = {"ok": True, "decision": "allow", "receipt_id": draft.receipt_id}
    extra = {} if request is None else {"request": request}
    return Reply(200, {**body, **grant, **extra})
