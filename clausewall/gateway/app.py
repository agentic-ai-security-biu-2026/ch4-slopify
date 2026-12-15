"""The gateway as a function: startup (``open_gateway``) and one request (``handle``).

``handle`` runs steps 1-2 of docs/CONTRACTS.md section 2 for every POST (auth, then JSON, then
the path, as the lab stub does) and hands the rest to the endpoint. ``POST /demo/clock`` exists
only in demo mode and has its own operator token (section 4). Before all that, a caller over its
rate limit is refused with 429 (``rate_limit``). No HTTP in here.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime

from clausewall.bundle import MANIFEST, Bundle, BundleError, load_bundle
from clausewall.canonical import sha256_json
from clausewall.catalog import EntityUid, entity_string
from clausewall.checker.client import CheckerClient, http_sender
from clausewall.gateway import failure
from clausewall.gateway.audit import (
    Anchoring,
    AuditLine,
    AuditLog,
    bundle_line,
)
from clausewall.gateway.config import Config
from clausewall.gateway.demo_clock import OPERATOR, is_operator, set_clock
from clausewall.gateway.demo_clock import PATH as DEMO_CLOCK_PATH
from clausewall.gateway.grants import approve, elevate, open_session
from clausewall.gateway.pending import list_pending, read_tiers
from clausewall.gateway.pipeline import (
    AUDIT_UNAVAILABLE,
    AuditSink,
    DeniedError,
    Deps,
    Draft,
    Payload,
    Reply,
    Request,
    authenticate,
    deny,
    new_draft,
    parse_object,
    real_now,
    refuse,
    write_decision,
)
from clausewall.gateway.rate_limit import RATE_LIMITED, Caller, RateLimiter, more_refused
from clausewall.gateway.state import StateStore
from clausewall.gateway.tool_call import call_tool
from clausewall.gateway.upstream import backend_caller, preflight_caller
from clausewall.witness.client import WitnessClient

Endpoint = Callable[[Deps, Draft, EntityUid, Payload, Request], Reply]
ENDPOINTS: Mapping[str, Endpoint] = {
    "/tools/call": call_tool,
    "/sessions": open_session,
    "/approvals": approve,
    "/elevations": elevate,
    "/pending": list_pending,
}


INTERNAL_ERROR = Reply(500, {"ok": False, "error": "internal_error"})


class _OnRecord:
    """The audit log of one request, remembering whether its decision line is on disk."""

    def __init__(self, sink: AuditSink) -> None:
        self._sink = sink
        self.decided = False

    def append(self, event: Mapping[str, object]) -> AuditLine:
        line = self._sink.append(event)
        self.decided = self.decided or line.get("event") == "decision"
        return line


def handle(deps: Deps, request: Request) -> Reply:
    """One POST: exactly one decision line, unless the log cannot be written (500, nothing ran)
    or the caller is over its limit (429: ``_over_limit``). An unexpected exception is a deny
    ``internal_error`` on the record, if the request had no decision line yet."""
    caller = _caller(deps, request)
    refused = _over_limit(deps, caller)
    if refused is not None:
        return refused
    record = _OnRecord(deps.audit)
    try:
        return _answer(replace(deps, audit=record), request)
    except Exception as exc:
        failure.report(f"POST by {caller}", exc)
        if not record.decided:
            draft = replace(new_draft(deps), principal=caller)
            if refuse(deps, draft, deny("internal_error")) is AUDIT_UNAVAILABLE:
                return AUDIT_UNAVAILABLE
        return INTERNAL_ERROR


def refuse_malformed(deps: Deps, status: int) -> Reply:
    """A POST that is not valid HTTP (its request line or headers cannot be read): on the record
    as ``bad_request``, counted with the callers that have no valid token."""
    refused = _over_limit(deps, None)
    if refused is not None:
        return refused
    if refuse(deps, new_draft(deps), deny("bad_request")) is AUDIT_UNAVAILABLE:
        return AUDIT_UNAVAILABLE
    return Reply(status, {"error": "bad_request"})


def _caller(deps: Deps, request: Request) -> Caller:
    """Whose allowance the request spends."""
    if is_operator(deps, request):
        return OPERATOR
    try:
        return entity_string(authenticate(deps, request))
    except DeniedError:
        return None


def _over_limit(deps: Deps, caller: Caller) -> Reply | None:
    """The 429 of a caller over its limit, else None. Only the first refusal of a window writes
    its own line; ``record_refusals`` writes how many followed."""
    refusal = deps.limiter.check(caller)
    if refusal is None:
        return None
    if refusal.first:
        draft = replace(new_draft(deps), principal=caller)
        if refuse(deps, draft, deny(RATE_LIMITED)) is AUDIT_UNAVAILABLE:
            return AUDIT_UNAVAILABLE
    return Reply(
        429,
        {"error": RATE_LIMITED, "retry_after_seconds": refusal.retry_after},
        {"Retry-After": str(refusal.retry_after)},
    )


def record_refusals(deps: Deps, everything: bool = False) -> None:
    """One line per caller for the refusals of its ended windows that have no line of their own
    (``everything``: of the running windows too, at shutdown). A count that cannot be written
    goes to stderr: the server's loop must survive it."""
    for caller, count in deps.limiter.take_refusals(everything):
        draft = replace(new_draft(deps), principal=caller)
        try:
            write_decision(deps, draft, deny(more_refused(count)))
        except Exception as exc:
            failure.report(f"recording {count} refused POSTs by {caller}", exc)


def _answer(deps: Deps, request: Request) -> Reply:
    if request.path == DEMO_CLOCK_PATH and deps.demo_clock_token is not None:
        return set_clock(deps, request)
    draft = new_draft(deps)
    try:
        principal = authenticate(deps, request)  # 1
        draft = replace(draft, principal=entity_string(principal))
        payload = parse_object(request)  # 2
        endpoint = ENDPOINTS.get(request.path)
        if endpoint is None:
            raise DeniedError(deny("not_found"))
    except DeniedError as refusal:
        return refuse(deps, draft, refusal.decision)
    return endpoint(deps, draft, principal, payload, request)


def healthz(deps: Deps) -> Reply:
    """Liveness, the bundle, and the newest audit anchor (for an operator to record elsewhere)."""
    bundle = deps.bundle
    anchor = deps.audit.latest_anchor() if isinstance(deps.audit, AuditLog) else None
    return Reply(
        200,
        {
            "ok": True,
            "bundle_ok": bundle is not None,
            "bundle_sha256": None if bundle is None else bundle.sha256,
            "audit_anchor": None
            if anchor is None
            else {"line_count": anchor.line_count, "head": anchor.head, "ts": anchor.ts},
        },
    )


def _manifest_sha256(config: Config) -> str | None:
    try:
        return sha256_json(json.loads((config.bundle_dir / MANIFEST).read_bytes()))
    except Exception:  # unreadable or not canonical: no hash to stamp on lines
        return None


def open_gateway(config: Config, clock: Callable[[], datetime] = real_now) -> Deps:
    """Open (and verify) the audit log, load the bundle and audit the result.

    Raises AuditError if the audit chain does not verify or cannot be written: the gateway must
    not start. An invalid bundle or a missing pin does NOT stop it: it starts and denies every
    request with ``bundle_invalid`` (section 8)."""
    witness = None if config.witness is None else WitnessClient(config.witness)
    anchoring = Anchoring(path=config.anchor_path)
    audit = AuditLog(config.audit_path, config.receipt_key, anchoring, witness)
    bundle: Bundle | None
    try:
        bundle, reason = load_bundle(config.bundle_dir, config.bundle_pin), None
    except BundleError as exc:
        bundle, reason = None, str(exc)
    deps = Deps(
        bundle=bundle,
        bundle_sha256=_manifest_sha256(config),
        tokens=config.tokens,
        store=StateStore(),
        audit=audit,
        backend=backend_caller(config.backend_url),
        preflight=None
        if config.lab_gateway_url is None
        else preflight_caller(config.lab_gateway_url, config.lab_gateway_token),
        demo_clock_token=config.demo_clock_token,
        clock=clock,
        tiers=read_tiers(config.bundle_dir, bundle),
        limiter=RateLimiter(config.posts_per_minute),
        checker=None
        if config.checker is None
        else CheckerClient(config.checker.public_key, http_sender(config.checker), clock),
    )
    audit.append(bundle_line(new_draft(deps).stamp, ok=bundle is not None, reason=reason))
    return deps
