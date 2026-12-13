"""``POST /tools/call``: steps 3-11 of docs/CONTRACTS.md section 2.1, top to bottom.

Steps 1-2 (auth, JSON) ran in ``app.handle``. The first failing step decides; nothing reaches the
backend unless Cedar allowed it, the decision line is on disk, and the preflight (if on) agreed.
"""

from dataclasses import dataclass, replace
from datetime import datetime

from clausewall.bundle import Bundle
from clausewall.catalog import (
    CallTarget,
    CallValidationError,
    EntityUid,
    entity_string,
    validate_call,
)
from clausewall.gateway.audit import AuditError, AuditLine, result_line
from clausewall.gateway.engine import Decision, decide
from clausewall.gateway.facts import build_context, config_sha256, request_id
from clausewall.gateway.pipeline import (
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
    consume_approvals,
    current_session,
    mark_pending,
    record_execution,
)
from clausewall.gateway.upstream import BackendReply


@dataclass(frozen=True)
class Call:
    """A tool call that passed steps 3-7."""

    bundle: Bundle
    principal: EntityUid
    session_id: str
    tool: str
    args: dict[str, object]
    target: CallTarget
    now: datetime

    @property
    def request_id(self) -> str:
        return request_id(self.principal, self.tool, self.args)


def call_tool(
    deps: Deps, draft: Draft, principal: EntityUid, payload: Payload, request: Request
) -> Reply:
    tool, args = payload.get("tool"), payload.get("args")
    draft = replace(
        draft, tool=tool if isinstance(tool, str) else None, args_sha256=hash_or_none(args)
    )
    try:
        bundle = valid_bundle(deps)  # 3
        draft, now = request_clock(deps, draft, request)  # 4
        session_id = _session(deps, principal, request)  # 5
        draft = replace(draft, session_id=session_id)
        name, checked, target = _catalog(bundle, tool, args)  # 6
        call = Call(bundle, principal, session_id, name, checked, target, now)
        draft = replace(draft, resource=entity_string(target.resource), request_id=call.request_id)
        if principal not in bundle.principals:  # 7
            raise DeniedError(deny("unknown_principal"))
        decision = _decide_and_consume(deps, call)  # 8
        if decision.outcome == "allow" and not _preflight_passes(deps, call):  # 9
            raise DeniedError(deny("lab_gateway_denied"))
    except DeniedError as refusal:
        return refuse(deps, draft, refusal.decision)
    try:
        decided = write_decision(deps, draft, decision)  # 10
    except AuditError:
        return AUDIT_UNAVAILABLE
    if decision.outcome == "require_approval":
        deps.store.update(lambda state: (mark_pending(state, call.request_id), None))
    if decision.outcome != "allow":
        return denial_reply(draft, decision)
    return _execute(deps, draft, decided, call)  # 11


def _session(deps: Deps, principal: EntityUid, request: Request) -> str:
    """Step 5 (section 3): exactly one ``X-Session-Id``, the principal's current session."""
    values = request.headers.get("x-session-id", ())
    if not values:
        raise DeniedError(deny("no_session"))
    current = current_session(deps.store.snapshot(), principal)
    if len(values) != 1 or current is None or values[0] != current:
        raise DeniedError(deny("session_mismatch"))
    return current


def _catalog(
    bundle: Bundle, tool: object, args: object
) -> tuple[str, dict[str, object], CallTarget]:
    """Step 6 (section 6): known tool, exactly the catalog's args, an environment that exists."""
    if not isinstance(tool, str):
        raise DeniedError(deny("unknown_tool"))
    try:
        target = validate_call(bundle.catalog, bundle.environment_ids, tool, args)
    except CallValidationError as exc:
        raise DeniedError(deny(exc.reason)) from exc
    return tool, dict(args), target  # type: ignore[call-overload]  # validate_call: a dict


def _preflight_passes(deps: Deps, call: Call) -> bool:
    """Step 9 (section 1): the lab stub as a second gate, only when it is configured.
    A preflight that raises is a failed preflight: denied and on the record, never a bare 500."""
    try:
        return deps.preflight is None or deps.preflight(call.tool, call.args) is True
    except Exception:
        return False


def _call_backend(deps: Deps, call: Call) -> BackendReply:
    """The backend call never raises: an exception is a failed call, so it gets a result line."""
    try:
        return deps.backend(call.tool, call.args)
    except Exception:
        return BackendReply(False, None, "backend_unreachable", None)


def _decide_and_consume(deps: Deps, call: Call) -> Decision:
    """Step 8, atomically. Facts are read, Cedar decides and, if the allow rested on approvals,
    those approvals are spent, all under the state lock: two identical approved calls racing
    each other see the approvals exactly once, so exactly one of them is allowed. Cedar takes
    ~100 us, so holding the lock here is cheap; the backend call happens later, outside it.

    Spent approvals stay spent even if the call then fails to run (preflight, audit, backend):
    a retry is held again and needs fresh approvals. That is the fail-closed direction."""

    def step(state: GatewayState) -> tuple[GatewayState, Decision]:
        try:
            context = build_context(
                state,
                call.bundle.parameters,
                call.bundle.catalog,
                call.principal,
                call.session_id,
                call.tool,
                call.args,
                call.now,
            )
        except Exception:  # a fact that cannot be computed is a deny, never an allow
            return state, deny("evaluation_error")
        decision = decide(
            call.bundle, call.principal, call.target.action, call.target.resource, context
        )
        if decision.outcome == "allow" and context.fresh_approver_count > 0:
            return consume_approvals(state, call.request_id), decision
        return state, decision

    return deps.store.update(step)


def _execute(deps: Deps, draft: Draft, decided: AuditLine, call: Call) -> Reply:
    """Step 11: backend, then the result line, then (only on success) the evidence for P3b/P4."""
    reply = _call_backend(deps, call)
    receipt = {"decision": "allow", "receipt_id": draft.receipt_id}
    try:
        deps.audit.append(
            result_line(
                draft.stamp,
                decided=decided,
                ok=reply.ok,
                result_sha256=reply.result_sha256,
                error=reply.error,
            )
        )
    except AuditError:
        # Residual risk, stated honestly: the backend has already been called and may have
        # changed state, but no result line exists. Say so, and record no evidence: an
        # unrecorded execution never backs a claim (P4) or a checked config (P3b).
        return Reply(
            500, {"ok": False, **receipt, "error": "audit_unavailable", "backend_called": True}
        )
    if not reply.ok:
        return Reply(502, {"ok": False, **receipt, "error": reply.error})
    passed = reply.result.get("passed") if isinstance(reply.result, dict) else None
    config = config_sha256(call.bundle.catalog, call.tool, call.args) or None
    deps.store.update(
        lambda state: (
            record_execution(state, call.principal, call.session_id, call.tool, config, passed),
            None,
        )
    )
    return Reply(200, {"ok": True, **receipt, "result": reply.result})
