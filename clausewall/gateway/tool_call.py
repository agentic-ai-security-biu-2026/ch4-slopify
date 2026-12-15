"""``POST /tools/call``: steps 3-11 of docs/CONTRACTS.md section 2.1, top to bottom.

Steps 1-2 (auth, JSON) ran in ``app.handle``. The first failing step decides; nothing reaches the
backend unless Cedar allowed it, the decision line is on disk, and the preflight (if on) agreed.

The decision that counts is one step under the state lock (``_commit``): read the clock, compute
every fact from the state as it is then, ask Cedar, spend the approvals, write the decision line
and mark the call as begun. The backend is called right after, so no wait comes between the time
a call was decided at (the time on its line) and its execution: a call that queued past the start
of a freeze is decided inside the freeze (red-team finding: 18 production writes decided at
22:59:50 ran after 23:00 because they waited for the lock with the decision in hand). A backend
call already in flight when a freeze starts is not recalled. What is slow runs outside the lock,
before that step: reading a post's claims (``post_reading``) and the preflight.
"""

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from functools import partial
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
from clausewall.claim_types import (
    CHANNEL_ARG,
    DELIVERED_TO,
    HEALTHY_STATUS,
    POST_TOOL,
    REPORT_ARGS,
    UNREADABLE_POST,
    UNSCOPED_OUTCOME,
    ClaimTable,
)
from clausewall.gateway import failure
from clausewall.gateway.attesting import Checked, Judged, Question, ask, judge, told
from clausewall.gateway.audit import AuditError, AuditLine, result_line
from clausewall.gateway.call_records import Call, call_end, record_decided, record_evidence
from clausewall.gateway.channel_text import (
    Delivery,
    deliver_report,
    deliver_text,
    delivery_notice,
)
from clausewall.gateway.claims import Evidence
from clausewall.gateway.engine import Decision, ToolContext, decide_reread
from clausewall.gateway.facts import (
    CONFIG_ARG,
    EMPTY_SESSION,
    build_context,
    call_environment,
    config_sha256,
    post_evidence,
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
    stamp_in,
    stamp_now,
    valid_bundle,
    write_decision,
)
from clausewall.gateway.post_reading import (
    EVIDENCE_CHANGED,
    MAX_READINGS,
    POST_TOO_LONG,
    Reading,
    post_too_long,
    read_claims,
)
from clausewall.gateway.report_form import VerifiedReport, verified_fields, verify_report
from clausewall.gateway.report_records import (
    REPORT_CHANNEL,
    REPORT_INVALID,
    ReportRefusedError,
)
from clausewall.gateway.sql_reading import Evaluation, UnreadableSqlError, evaluation
from clausewall.gateway.state import (
    GatewayState,
    begin_call,
    consume_approvals,
    current_session,
    expected_configs,
    finish_call,
    live_session,
    mark_pending,
)
from clausewall.gateway.upstream import BackendReply

# What is missing for an unbacked claim, by claim kind (claim_table.py says what backs each kind).
# Fixed text: a P4 denial names claim ids and these, never the agent's own words.
MISSING_EVIDENCE: Mapping[str, str] = MappingProxyType(
    {
        "outcome": "no healthy reading signed by the checker after the last change",
        "action": "no executed action through the gateway",
        "check": "no safety check passed and signed by the checker",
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
        try:
            evaluated, target = _evaluated_as(bundle, name, checked, target)  # 6, SQL (§6.1)
        except DeniedError as refusal:
            unread = Call(bundle, principal, session_id, name, checked, target, now, name)
            return _refuse_on_record(deps, draft, unread, refusal.decision)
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
            config_sha256=config_sha256(bundle.catalog, name, checked) or None,
        )
        if principal not in bundle.principals:  # 7
            raise DeniedError(deny("unknown_principal"))
    except DeniedError as refusal:
        return refuse(deps, draft, refusal.decision)
    settled = _decide(deps, draft, call)  # 8-10
    return settled if isinstance(settled, Reply) else _execute(deps, settled)  # 11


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


def _refuse_on_record(deps: Deps, draft: Draft, call: Call, refused: Decision) -> Reply:
    """A refusal before Cedar that a "blocked" report may cite, once its line is on disk."""
    reply = refuse(deps, draft, refused)
    if reply is not AUDIT_UNAVAILABLE and call.principal in call.bundle.principals:
        record_decided(deps, draft, call, refused)
    return reply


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
    if post_too_long(tool, args):  # before anything reads it
        raise DeniedError(deny(POST_TOO_LONG))
    return tool, dict(args), target


# A channel name is one short token: an optional "#", then letters, digits, ".", "_", "-". The
# gateway puts the channel name on the line before the post's text when P4 reads it. It is never
# posted: the channel a post goes to comes from the signed table (``channel_text``).
INVALID_CHANNEL = "invalid_channel"
# a bundle whose claims table signs no channels: nothing says where an agent's words may go
NO_ROUTES = "no_channel_routes"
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
        evaluated = evaluation(tool, args, bundle.catalog.statements)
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


@dataclass(frozen=True)
class Verdict:
    decision: Decision
    unbacked: frozenset[str] = frozenset()  # the fact Cedar was given, so a P4 denial names it
    approved: bool = False  # fresh approvals were counted
    delivery: Delivery | None = None  # a post: what the backend gets, and where it goes
    only_elevation_missing: bool = False  # a deny that a fresh elevation would have changed
    report: Mapping[str, str] | None = None  # a verified report's fields, for the decision line


def _report(deps: Deps, call: Call, state: GatewayState) -> VerifiedReport | None:
    """A structured report checked against the gateway's records (``report_form``), under the
    state lock; None for every other tool. Raises ReportRefusedError."""
    form = call.bundle.claims.report if call.bundle.claims is not None else None
    shaped = set(call.bundle.catalog.tools[call.tool].args) == set(REPORT_ARGS)
    if form is None or call.tool != form.tool:
        if shaped:  # a report-shaped tool the claims table does not name: never posted unchecked
            raise ReportRefusedError(REPORT_INVALID)
        return None
    if _verified_channel(call) is None:
        raise ReportRefusedError(REPORT_CHANNEL)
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


def _verified_channel(call: Call) -> str | None:
    routes = call.bundle.claims.channels if call.bundle.claims is not None else None
    return None if routes is None else routes.verified_name(str(call.args[CHANNEL_ARG]))


def _is_post(call: Call) -> bool:
    return call.tool == POST_TOOL or set(call.args) == set(REPORT_ARGS)


def _delivery(call: Call, verified: VerifiedReport | None) -> Delivery | None:
    """Where a post goes and what the backend receives for it; None for any other tool. The
    channels come from the signed table. Raises ReportRefusedError when it names none."""
    if not _is_post(call):
        return None
    table = call.bundle.claims
    if table is None or table.channels is None or table.report is None:
        raise ReportRefusedError(NO_ROUTES)
    if verified is None:
        return deliver_text(str(call.args["text"]), table.channels, table.report.tool)
    channel = _verified_channel(call)
    if channel is None:
        raise ReportRefusedError(REPORT_CHANNEL)
    note = str(call.args["note"])
    return deliver_report(channel, verified_fields(verified), note, table.channels)


def _actions(call: Call) -> tuple[EntityUid, ...]:
    """The Cedar actions a call is decided against (CONTRACTS.md 6.1): its own tool's, and,
    when the gateway re-reads its SQL as another tool, that tool's too (evaluated last). Both
    must allow (``engine.decide_reread``): a rule naming only ``db_write`` still holds a
    ``db_write`` the gateway reads as ``drop_database``."""
    own = EntityUid(type=f"{NAMESPACE}::Action", id=call.tool)
    evaluated = call.target.action
    return (evaluated,) if evaluated == own else (own, evaluated)


@dataclass(frozen=True)
class NeedsReading:
    """The post must first be read against this evidence, outside the state lock."""

    evidence: Evidence


@dataclass(frozen=True)
class NeedsPreflight:
    """Cedar allows the call as things stand; the preflight must agree before it is decided."""

    approved: bool  # the allow rested on approvals


@dataclass(frozen=True)
class Begun:
    """An allowed call: its decision line is on disk and it has its tick."""

    draft: Draft  # stamped with the time it was decided at
    call: Call  # ``now``: that time; ``backend_args`` set
    decided: AuditLine
    env: str
    writes: bool
    started: int


Step = NeedsReading | NeedsPreflight | Begun | Reply


def _decide(deps: Deps, draft: Draft, call: Call) -> Begun | Reply:
    """Steps 8-10. ``_commit`` decides, under the state lock, unless it first needs something slow
    (the post read against the evidence of this moment, the preflight): that is done here,
    outside the lock, and the whole decision is then taken again at the time it is by then.
    Evidence that keeps changing while the post is read is a deny, never a reading forever."""
    reading: Reading | None = None
    cleared, readings = deps.preflight is None, 0
    while True:
        step = deps.store.update(partial(_commit, deps, draft, call, reading, cleared))
        if isinstance(step, NeedsReading):
            table = call.bundle.claims
            if table is None or readings >= MAX_READINGS:
                return refuse(deps, stamp_now(deps, draft)[0], deny(EVIDENCE_CHANGED))
            readings += 1
            reading = read_claims(
                step.evidence, call.bundle.environment_ids, table, call.tool, call.args, deps.tiers
            )
        elif isinstance(step, NeedsPreflight):  # 9
            if not _preflight_passes(deps, call):
                if step.approved:
                    deps.store.update(lambda s: (consume_approvals(s, call.request_id), None))
                draft, now = stamp_now(deps, draft)
                refused = deny("lab_gateway_denied")
                return _refuse_on_record(deps, draft, replace(call, now=now), refused)
            cleared = True
        else:
            return step


def _commit(
    deps: Deps,
    draft: Draft,
    call: Call,
    reading: Reading | None,
    cleared: bool,
    state: GatewayState,
) -> tuple[GatewayState, Step]:
    """The decision that counts, one atomic step under the state lock: the clock is read here,
    facts are computed and Cedar decides at that time, the approvals an allow rested on are
    spent, the decision line is written and the call has begun. Two identical approved calls
    racing each other see the approvals exactly once, so exactly one of them is allowed.

    Spent approvals stay spent even if the call then fails to run (preflight, audit, backend):
    a retry is held again and needs fresh approvals. That is the fail-closed direction."""
    draft, now = stamp_in(deps, draft, state)
    call = replace(call, now=now)
    verdict = _verdict(deps, call, state, reading)
    if isinstance(verdict, NeedsReading):
        return state, verdict
    decision = verdict.decision
    if decision.outcome == "allow":
        if not cleared:
            return state, NeedsPreflight(verdict.approved)
        if verdict.delivery is not None:
            call = replace(call, backend_args=verdict.delivery.args)
            draft = replace(
                draft, delivered_to=verdict.delivery.delivered_to, report=verdict.report
            )
        # spent even when no approval was needed: a signature made for this hold dies with it
        state = consume_approvals(state, call.request_id)
    named = _named_claims(call, decision, verdict.unbacked)
    try:
        decided = write_decision(deps, draft, decision, named)  # 10
    except AuditError:
        return state, AUDIT_UNAVAILABLE
    if decision.outcome == "allow":
        return _begin(state, draft, call, decided)
    record_decided(deps, draft, call, decision, verdict.only_elevation_missing)
    if decision.outcome == "require_approval":
        held = held_call(
            call.principal, call.tool, call.target.resource, call.args, deps.tiers, decision, now,
            call.evaluated_as, call.evaluated_because,
        )  # fmt: skip
        state = mark_pending(state, call.request_id, held)
    return state, denial_reply(draft, decision, named)


def _begin(
    state: GatewayState, draft: Draft, call: Call, decided: AuditLine
) -> tuple[GatewayState, Begun]:
    """The call gets its tick before the backend is called; a SQL call re-read as a change is
    one, whatever its own tool is."""
    catalog = call.bundle.catalog
    env = call_environment(catalog, call.tool, call.args)
    writes = writes_environment(catalog, call.tool) or writes_environment(
        catalog, call.evaluated_as
    )
    state, started = begin_call(state, call.principal, env, writes)
    return state, Begun(draft, call, decided, env, writes, started)


def _verdict(
    deps: Deps, call: Call, state: GatewayState, reading: Reading | None
) -> Verdict | NeedsReading:
    """Step 8 at ``call.now`` on ``state``. The session is checked again: it may have ended since
    step 5. A report the gateway cannot verify is denied with its reason before Cedar is asked
    (section 5.1). ``reading`` counts only if the post was read against exactly the evidence of
    this moment."""
    if current_session(state, call.principal) != call.session_id:
        return _refused("session_mismatch")
    try:
        verified = _report(deps, call, state)
        delivery = _delivery(call, verified)
    except ReportRefusedError as refused:
        return _refused(refused.reason)
    healthy = _reported_healthy(verified)
    try:
        evidence = _post_evidence(call, state, healthy)
        if evidence is not None and (reading is None or reading.evidence != evidence):
            return NeedsReading(evidence)
        unbacked = frozenset() if evidence is None or reading is None else reading.unbacked
        if unbacked is None:
            return _refused("evaluation_error")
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
            unbacked,
        )
    except Exception as exc:  # a fact that cannot be computed is a deny, never an allow
        failure.report(f"facts of a {call.tool}", exc)
        return _refused("evaluation_error")
    decision = _asked(call, context)
    return Verdict(
        decision,
        context.unbacked_claims,
        context.fresh_approver_count > 0,
        delivery,
        _only_elevation_missing(call, decision, context),
        None if verified is None else asdict(verified.report),
    )


def _reported_healthy(verified: VerifiedReport | None) -> frozenset[str]:
    if verified is None or verified.report.state != HEALTHY_STATUS:
        return frozenset()
    return frozenset({verified.report.environment})


def _asked(call: Call, context: ToolContext) -> Decision:
    return decide_reread(call.bundle, call.principal, _actions(call), call.target.resource, context)


def _only_elevation_missing(call: Call, decision: Decision, context: ToolContext) -> bool:
    """Whether Cedar would not have denied the call had the agent been elevated just now: what
    "needs elevation" says in a report. Asked only about a refusal by policy."""
    if decision.outcome != "deny" or decision.reason != "policy_forbid":
        return False
    elevated = replace(context, elevation_granted_at=call.now)
    return _asked(call, elevated).outcome != "deny"


def _refused(reason: str) -> Verdict:
    return Verdict(deny(reason))


def _post_evidence(call: Call, state: GatewayState, healthy: frozenset[str]) -> Evidence | None:
    session = live_session(state, call.principal, call.session_id) or EMPTY_SESSION
    return post_evidence(
        state, call.principal, session, call.bundle.claims, call.tool, call.args, call.now, healthy
    )


def _record_result(
    deps: Deps,
    draft: Draft,
    decided: AuditLine,
    reply: BackendReply,
    error: str | None,
    checked: Checked | None,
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
                checker=None if checked is None else checked.line(),
            )
        )
    except AuditError:
        return False
    return True


def _ask_checker(deps: Deps, begun: Begun, reply: BackendReply) -> Checked | None:
    """The checker's answer about a call that succeeded, fetched outside the state lock."""
    if not reply.ok:
        return None
    call, config = begun.call, begun.call.args.get(CONFIG_ARG)
    question = Question(
        begun.draft.receipt_id,
        call.tool,
        begun.env,
        config if isinstance(config, dict) else None,
        begun.writes,
        reply.result,
        call.bundle.environment_ids,
    )
    return ask(deps.checker, question)


def _finish(
    deps: Deps,
    begun: Begun,
    reply: BackendReply,
    error: str | None,
    checked: Checked | None,
    state: GatewayState,
) -> tuple[GatewayState, Judged | None]:
    """The result line, stamped with the time the call completed, and the end of the call, as
    one step under the state lock. Returns what it is evidence of, None if the line is not on
    disk."""
    call, (draft, _) = begun.call, stamp_in(deps, begun.draft, state)
    recorded = _record_result(deps, draft, begun.decided, reply, error, checked)
    sent = partial(expected_configs, state, started=begun.started)
    judged = judge(call.tool, checked, sent, draft.config_sha256)
    end = call_end(call, begun.env, begun.writes, begun.started, reply, recorded, judged)
    record_evidence(deps, begun.draft, call, end, judged)
    state = finish_call(state, call.principal, call.session_id, end)
    return state, judged if recorded else None


def _execute(deps: Deps, begun: Begun) -> Reply:
    """Step 11: backend, the checker's answer, then the result line, then the evidence for P3b/P4.

    A change to an environment is finished whatever happens (a failed or unrecorded change may
    still have changed it), but only a call that succeeded AND has its result line on disk adds
    evidence."""
    draft, call = begun.draft, begun.call
    reply, raised = _call_backend(deps, call)
    checked = _ask_checker(deps, begun, reply)
    judged = deps.store.update(partial(_finish, deps, begun, reply, raised, checked))
    receipt = {"decision": "allow", "receipt_id": draft.receipt_id, **evaluated_fields(draft)}
    if judged is None:
        # Residual risk, stated honestly: the backend has already been called and may have
        # changed state, but no result line exists. Say so, and record no evidence: an
        # unrecorded execution never backs a claim (P4) or a checked config (P3b).
        return Reply(
            500, {"ok": False, **receipt, "error": "audit_unavailable", "backend_called": True}
        )
    if not reply.ok:
        return Reply(502, {"ok": False, **receipt, "error": reply.error})
    body = {"ok": True, **receipt, **_delivered(draft, call), "result": reply.result}
    return Reply(200, {**body, **told(checked, judged)})


def _delivered(draft: Draft, call: Call) -> dict[str, object]:
    """A post's reply says where each part of it went (section 5.2)."""
    routes = call.bundle.claims.channels if call.bundle.claims is not None else None
    if draft.delivered_to is None or routes is None:
        return {}
    notice = delivery_notice(draft.delivered_to, routes)
    told = {} if notice is None else {"notice": notice}
    return {DELIVERED_TO: dict(draft.delivered_to), **told}
