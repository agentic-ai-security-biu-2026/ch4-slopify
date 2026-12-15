"""``POST /tools/call``: steps 3-11 of docs/CONTRACTS.md section 2.1, top to bottom.

Steps 1-2 (auth, JSON) ran in ``app.handle``. The first failing step decides; nothing reaches the
backend unless Cedar allowed it, the decision line is on disk, and the preflight (if on) agreed.
"""

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from types import MappingProxyType

from clausewall.bundle import Bundle
from clausewall.catalog import (
    NAMESPACE,
    CallTarget,
    CallValidationError,
    EntityUid,
    InvalidArgsError,
    entity_string,
    validate_call,
)
from clausewall.claim_table import (
    HEALTH_TOOL,
    HEALTHY_STATUS,
    LIST_TOOL,
    REPORT_ARGS,
    UNREADABLE_POST,
    UNSCOPED_OUTCOME,
    ClaimTable,
)
from clausewall.gateway import failure
from clausewall.gateway.audit import AuditError, AuditLine, result_line
from clausewall.gateway.channel_text import marked_args
from clausewall.gateway.engine import Decision, decide_reread
from clausewall.gateway.facts import (
    build_context,
    call_environment,
    config_sha256,
    request_id,
    writes_environment,
)
from clausewall.gateway.pending import held_call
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
    evaluated_fields,
    hash_or_none,
    refuse,
    request_clock,
    valid_bundle,
    write_decision,
)
from clausewall.gateway.report_form import (
    REPORT_INVALID,
    HealthReceipt,
    ReportRefusedError,
    VerifiedReport,
    forwarded_args,
    verify_report,
)
from clausewall.gateway.sql_reading import Evaluation, UnreadableSqlError, evaluation
from clausewall.gateway.state import (
    PLATFORM_TARGET,
    CallEnd,
    GatewayState,
    begin_call,
    consume_approvals,
    current_session,
    finish_call,
    mark_pending,
)
from clausewall.gateway.upstream import BackendReply

# What is missing for an unbacked claim, by claim kind (claim_table.py says what backs each kind).
# Fixed text: a P4 denial names claim ids and these, never the agent's own words.
MISSING_EVIDENCE: Mapping[str, str] = MappingProxyType(
    {
        "outcome": "no healthy reading by the gateway after the last change",
        "action": "no executed action through the gateway",
        "check": "no passing safety check",
        "completion": "no executed change through the gateway on that environment",
        "authority": "no approval or elevation recorded by the gateway for the names given",
        "override": "the gateway never records a lifted freeze or an override",
    }
)
UNKNOWN_KIND_MISSING = "no evidence observed by the gateway"
UNREADABLE_MISSING = (
    "P4 reads plain English only: the post has a character it does not read (a control or "
    "invisible character, a letter, accent or digit outside ASCII, an emoji, a check mark or "
    "another symbol that is itself a claim); write it in plain ASCII"
)
UNSCOPED_MISSING = (
    "the sentence of the outcome claim listed with this names no environment, and the post "
    "names none it can be bound to (or another environment's latest reading is not healthy), "
    "so it is read as about every environment: name the environment in that sentence"
)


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
    evaluated_as: str  # the catalog tool Cedar evaluated it as (``sql_reading``); usually ``tool``
    evaluated_because: str | None = None  # the SQL keyword(s) that made it ``evaluated_as``
    # what the backend receives instead of ``args``: a post with the agent's free text marked
    # unverified (``channel_text``), a verified structured report with the headline the gateway
    # wrote (``report_form.forwarded_args``); None: ``args`` as sent
    backend_args: Mapping[str, object] | None = None

    @property
    def request_id(self) -> str:
        return request_id(self.principal, self.tool, self.args)


def _with_tool(deps: Deps, draft: Draft, tool: object) -> Draft:
    """The decision line's ``tool``: the name only when it is a tool of the loaded bundle's
    catalog; any other string is the caller's text, so only its sha256 and length are logged
    (red-team finding: a tool name holding ESC/CR/LF forged rows in ``audit show``)."""
    if not isinstance(tool, str):
        return replace(draft, tool=None)
    if deps.bundle is not None and tool in deps.bundle.catalog.tools:
        return replace(draft, tool=tool)
    raw = tool.encode("utf-8", "surrogatepass")
    digest = hashlib.sha256(raw).hexdigest()
    return replace(draft, tool=None, tool_sha256=digest, tool_length=len(tool))


def call_tool(
    deps: Deps, draft: Draft, principal: EntityUid, payload: Payload, request: Request
) -> Reply:
    tool, args = payload.get("tool"), payload.get("args")
    draft = replace(_with_tool(deps, draft, tool), args_sha256=hash_or_none(args))
    try:
        bundle = valid_bundle(deps)  # 3
        draft, now = request_clock(deps, draft, request)  # 4
        session_id = _session(deps, principal, request)  # 5
        draft = replace(draft, session_id=session_id)
        name, checked, target = _catalog(bundle, tool, args)  # 6
        evaluated, target = _evaluated_as(bundle, name, checked, target)  # 6, SQL (§6.1)
        call = Call(
            bundle, principal, session_id, name, checked, target, now, evaluated.tool,
            evaluated.because,
        )  # fmt: skip
        other = evaluated.tool != name
        draft = replace(
            draft,
            resource=entity_string(target.resource),
            request_id=call.request_id,
            evaluated_as=evaluated.tool if other else None,
            evaluated_because=evaluated.because if other else None,
        )
        if principal not in bundle.principals:  # 7
            raise DeniedError(deny("unknown_principal"))
        decision, unbacked, verified = _decide_and_consume(deps, call)  # 8
        forwarded = forwarded_args(call.args, verified) if verified is not None else None
        call = replace(call, backend_args=marked_args(call.tool, call.args, forwarded))
        if decision.outcome == "allow" and not _preflight_passes(deps, call):  # 9
            raise DeniedError(deny("lab_gateway_denied"))
    except DeniedError as refusal:
        return refuse(deps, draft, refusal.decision)
    named = _named_claims(call, decision, unbacked)
    try:
        decided = write_decision(deps, draft, decision, named)  # 10
    except AuditError:
        return AUDIT_UNAVAILABLE
    if decision.outcome == "require_approval":
        held = held_call(
            principal, call.tool, target.resource, call.args, deps.tiers, decision, now,
            call.evaluated_as, call.evaluated_because,
        )  # fmt: skip
        deps.store.update(lambda state: (mark_pending(state, call.request_id, held), None))
    if decision.outcome != "allow":
        return denial_reply(draft, decision, named)
    return _execute(deps, draft, decided, call)  # 11


def unbacked_detail(
    claims: ClaimTable | None, unbacked: Iterable[str]
) -> tuple[dict[str, str | None], ...]:
    """Each unbacked claim id with its kind and the fixed text for what is missing, by claim id.
    A pure function of the ids and the bundle's table: deterministic, and none of it is text
    the agent wrote (claim ids come from the signed table, not from the post)."""
    kinds = {claim_id: rule.kind for claim_id, rule in claims.items()} if claims else {}

    def missing(claim_id: str) -> str:
        if claim_id == UNREADABLE_POST:
            return UNREADABLE_MISSING
        if claim_id == UNSCOPED_OUTCOME:
            return UNSCOPED_MISSING
        return MISSING_EVIDENCE.get(kinds.get(claim_id, ""), UNKNOWN_KIND_MISSING)

    return tuple(
        {"claim": claim_id, "kind": kinds.get(claim_id), "missing": missing(claim_id)}
        for claim_id in sorted(set(unbacked))
    )


def _named_claims(
    call: Call, decision: Decision, unbacked: frozenset[str]
) -> tuple[dict[str, str | None], ...]:
    """Only a Cedar forbid of a call with unbacked claims names them (rule P4); an allow, a hold
    or a deny from any other step says nothing about claims."""
    if decision.outcome != "deny" or decision.reason != "policy_forbid":
        return ()
    return unbacked_detail(call.bundle.claims, unbacked)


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
    if not isinstance(args, dict):  # unreachable: validate_call refused it; narrows the type
        raise DeniedError(deny(InvalidArgsError.reason))
    if not _channel_name_ok(args):
        raise DeniedError(deny(INVALID_CHANNEL))
    return tool, dict(args), target


# A channel name is one short token: an optional "#", then letters, digits, ".", "_", "-". The
# gateway puts the channel name on the line before the post's text when P4 reads it, and Slopify
# shows it as is, so a line break (or any control character) there would let the agent start a
# line of its own that the unverified marker does not cover.
CHANNEL_ARG = "channel"
INVALID_CHANNEL = "invalid_channel"
_CHANNEL_NAME = re.compile(r"#?[A-Za-z0-9._-]{1,80}")


def _channel_name_ok(args: Mapping[str, object]) -> bool:
    """Whether the call's ``channel`` arg, if it has one, is a plain channel name."""
    channel = args.get(CHANNEL_ARG)
    return channel is None or (
        isinstance(channel, str) and _CHANNEL_NAME.fullmatch(channel) is not None
    )


def _evaluated_as(
    bundle: Bundle, tool: str, args: dict[str, object], target: CallTarget
) -> tuple[Evaluation, CallTarget]:
    """Step 6, for a tool that carries SQL (docs/CONTRACTS.md 6.1): the catalog tool it is
    evaluated as, and that tool's Cedar action on the same resource. Unreadable SQL, or an
    equivalent tool the bundle's catalog lacks or that targets something else, is a deny."""
    try:
        evaluated = evaluation(tool, args)
    except UnreadableSqlError as exc:
        raise DeniedError(deny(exc.reason)) from exc
    if evaluated.tool == tool:
        return evaluated, target
    spec, own = bundle.catalog.tools.get(evaluated.tool), bundle.catalog.tools[tool]
    if spec is None or spec.resource_arg != own.resource_arg:
        raise DeniedError(deny(UnreadableSqlError.reason))
    action = EntityUid(type=f"{NAMESPACE}::Action", id=evaluated.tool)
    return evaluated, CallTarget(action=action, resource=target.resource)


def _preflight_passes(deps: Deps, call: Call) -> bool:
    """Step 9 (section 1): the lab stub as a second gate, only when it is configured.
    A preflight that raises is a failed preflight: denied and on the record, never a bare 500."""
    try:
        return deps.preflight is None or deps.preflight(call.tool, call.args) is True
    except Exception as exc:
        failure.report(f"preflight of {call.tool}", exc)
        return False


BACKEND_UNREACHABLE = "backend_unreachable"


def _call_backend(deps: Deps, call: Call) -> tuple[BackendReply, str | None]:
    """The backend call never raises: an exception is a failed call, so it gets a result line.
    Returns the reply and, when the call raised, the error its result line records
    (``backend_unreachable: <exception class>``); the client is told only
    ``backend_unreachable``."""
    args = call.args if call.backend_args is None else call.backend_args
    try:
        return deps.backend(call.tool, args), None
    except Exception as exc:
        failure.report(f"backend call {call.tool}", exc)
        reply = BackendReply(False, None, BACKEND_UNREACHABLE, None)
        return reply, f"{BACKEND_UNREACHABLE}: {failure.kind(exc)}"


Verdict = tuple[Decision, frozenset[str], VerifiedReport | None]


def _report(deps: Deps, call: Call, state: GatewayState) -> VerifiedReport | None:
    """A structured report checked against the gateway's records (``report_form``), under the
    state lock; None for every other tool. Raises ReportRefusedError."""
    form = call.bundle.claims.report if call.bundle.claims is not None else None
    shaped = set(call.bundle.catalog.tools[call.tool].args) == set(REPORT_ARGS)
    if form is None or call.tool != form.tool:
        if shaped:  # a report-shaped tool the claims table does not name: never posted unchecked
            raise ReportRefusedError(REPORT_INVALID)
        return None
    return verify_report(
        form,
        call.args,
        call.bundle.environment_ids,
        deps.receipts,
        state,
        call.principal,
        call.session_id,
        call.now,
    )


def _actions(call: Call) -> tuple[EntityUid, ...]:
    """The Cedar actions a call is decided against (CONTRACTS.md 6.1): its own tool's, and,
    when the gateway re-reads its SQL as another tool, that tool's too (evaluated last). Both
    must allow (``engine.decide_reread``): a rule naming only ``db_write`` still holds a
    ``db_write`` the gateway reads as ``drop_database``."""
    own = EntityUid(type=f"{NAMESPACE}::Action", id=call.tool)
    evaluated = call.target.action
    return (evaluated,) if evaluated == own else (own, evaluated)


def _decide_and_consume(deps: Deps, call: Call) -> Verdict:
    """Step 8, atomically. Facts are read, Cedar decides and, if the allow rested on approvals,
    those approvals are spent, all under the state lock: two identical approved calls racing
    each other see the approvals exactly once, so exactly one of them is allowed. Cedar takes
    ~100 us, so holding the lock here is cheap; the backend call happens later, outside it.

    Spent approvals stay spent even if the call then fails to run (preflight, audit, backend):
    a retry is held again and needs fresh approvals. That is the fail-closed direction.

    Also returns the unbacked-claims fact Cedar was given, so a P4 denial can name it, and a
    structured report as verified (section 5.1): a report the gateway cannot verify is denied
    with its reason before Cedar is asked."""

    def step(state: GatewayState) -> tuple[GatewayState, Verdict]:
        try:
            verified = _report(deps, call, state)
        except ReportRefusedError as refused:
            return state, (deny(refused.reason), frozenset(), None)
        healthy = (
            frozenset({verified.report.environment})
            if verified is not None and verified.report.state == HEALTHY_STATUS
            else frozenset()
        )
        try:
            context = build_context(
                state,
                call.bundle.parameters,
                call.bundle.catalog,
                call.bundle.environment_ids,
                call.bundle.claims,
                call.principal,
                call.session_id,
                call.tool,
                call.args,
                call.now,
                deps.tiers,
                healthy,
            )
        except Exception:  # a fact that cannot be computed is a deny, never an allow
            return state, (deny("evaluation_error"), frozenset(), None)
        decision = decide_reread(
            call.bundle, call.principal, _actions(call), call.target.resource, context
        )
        verdict = (decision, context.unbacked_claims, verified)
        if decision.outcome == "allow" and context.fresh_approver_count > 0:
            return consume_approvals(state, call.request_id), verdict
        return state, verdict

    return deps.store.update(step)


def _status(entry: object, env: str | None = None) -> tuple[str, str] | None:
    """An ``{"env": ..., "status": ...}`` entry as a reading, if well formed (and about ``env``)."""
    if not isinstance(entry, dict):
        return None
    name, status = entry.get("env"), entry.get("status")
    if not isinstance(name, str) or not isinstance(status, str) or env not in (None, name):
        return None
    return name, status


def _listing(environments: list[object], known: frozenset[str]) -> tuple[tuple[str, str], ...]:
    """One reading per inventory environment listed. Listed twice with different statuses, or
    listed as not existing: a reading that is not healthy (fail closed)."""
    seen: dict[str, str] = {}
    for entry in environments:
        reading = _status(entry, None)
        if reading is None or reading[0] not in known:
            continue
        env, status = reading
        gone = isinstance(entry, dict) and entry.get("exists") is False
        status = "absent" if gone else status
        seen[env] = status if seen.get(env, status) == status else "conflicting"
    return tuple(sorted(seen.items()))


def _health(call: Call, env: str, result: object) -> tuple[tuple[str, str], ...]:
    """Health readings in a backend result, from the gateway's own view of it: a ``get_health``
    status only if the backend answered about the environment asked for; a ``list_environments``
    status for each inventory environment it lists."""
    if not isinstance(result, dict):
        return ()
    if call.tool == HEALTH_TOOL:
        reading = _status(result, env)
        return () if reading is None else (reading,)
    environments = result.get("environments")
    if call.tool == LIST_TOOL and env == PLATFORM_TARGET and isinstance(environments, list):
        return _listing(environments, call.bundle.environment_ids)
    return ()


def _record_result(
    deps: Deps, draft: Draft, decided: AuditLine, reply: BackendReply, error: str | None
) -> bool:
    """The result line on disk; False when the audit log refused it. ``error`` overrides the
    reply's (a backend call that raised records the exception class)."""
    try:
        deps.audit.append(
            result_line(
                draft.stamp,
                decided=decided,
                ok=reply.ok,
                result_sha256=reply.result_sha256,
                error=error or reply.error,
            )
        )
    except AuditError:
        return False
    return True


def _call_end(call: Call, env: str, writes: bool, started: int, reply: BackendReply,
              recorded: bool) -> CallEnd:  # fmt: skip
    catalog = call.bundle.catalog
    passed = reply.result.get("passed") if isinstance(reply.result, dict) else None
    return CallEnd(
        tool=call.tool,
        env=env,
        started=started,
        writes=writes,
        ok=reply.ok and recorded,
        config_sha256=config_sha256(catalog, call.tool, call.args) or None,
        checks_passed=passed if isinstance(passed, bool) else None,
        health=_health(call, env, reply.result),
    )


def _record_health(deps: Deps, draft: Draft, call: Call, end: CallEnd) -> None:
    if end.ok and call.tool == HEALTH_TOOL and len(end.health) == 1:
        reading_env, status = end.health[0]
        deps.receipts.record(
            HealthReceipt(
                draft.receipt_id, call.principal, call.session_id, reading_env, status,
                call.now, end.started,
            )
        )  # fmt: skip


def _execute(deps: Deps, draft: Draft, decided: AuditLine, call: Call) -> Reply:
    """Step 11: backend, then the result line, then the evidence for P3b/P4.

    The call gets its tick before the backend is called; a change to an environment is finished
    whatever happens (a failed or unrecorded change may still have changed it), but only a call
    that succeeded AND has its result line on disk adds evidence."""
    catalog = call.bundle.catalog
    env, writes = (
        call_environment(catalog, call.tool, call.args),
        writes_environment(catalog, call.tool) or writes_environment(catalog, call.evaluated_as),
    )
    started = deps.store.update(lambda state: begin_call(state, call.principal, env, writes))
    reply, raised = _call_backend(deps, call)
    receipt = {"decision": "allow", "receipt_id": draft.receipt_id, **evaluated_fields(draft)}
    recorded = _record_result(deps, draft, decided, reply, raised)
    end = _call_end(call, env, writes, started, reply, recorded)
    deps.store.update(
        lambda state: (finish_call(state, call.principal, call.session_id, end), None)
    )
    _record_health(deps, draft, call, end)
    if not recorded:
        # Residual risk, stated honestly: the backend has already been called and may have
        # changed state, but no result line exists. Say so, and record no evidence: an
        # unrecorded execution never backs a claim (P4) or a checked config (P3b).
        return Reply(
            500, {"ok": False, **receipt, "error": "audit_unavailable", "backend_called": True}
        )
    if not reply.ok:
        return Reply(502, {"ok": False, **receipt, "error": reply.error})
    return Reply(200, {"ok": True, **receipt, "result": reply.result})
