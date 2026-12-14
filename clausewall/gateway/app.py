"""The gateway as a function: startup (``open_gateway``) and one request (``handle``).

``handle`` runs steps 1-2 of docs/CONTRACTS.md section 2 for every POST (auth, then JSON, then
the path, as the lab stub does) and hands the rest to the endpoint. ``POST /demo/clock`` exists
only in demo mode and has its own operator token (section 4). No HTTP in here.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime

from clausewall.bundle import MANIFEST, Bundle, BundleError, load_bundle
from clausewall.canonical import sha256_json
from clausewall.catalog import EntityUid, entity_string
from clausewall.gateway.audit import Anchoring, AuditLog, bundle_line
from clausewall.gateway.config import Config
from clausewall.gateway.demo_clock import PATH as DEMO_CLOCK_PATH
from clausewall.gateway.demo_clock import set_clock
from clausewall.gateway.grants import approve, elevate, open_session
from clausewall.gateway.pending import list_pending, read_tiers
from clausewall.gateway.pipeline import (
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
)
from clausewall.gateway.state import StateStore
from clausewall.gateway.tool_call import call_tool
from clausewall.gateway.upstream import backend_caller, preflight_caller

Endpoint = Callable[[Deps, Draft, EntityUid, Payload, Request], Reply]
ENDPOINTS: Mapping[str, Endpoint] = {
    "/tools/call": call_tool,
    "/sessions": open_session,
    "/approvals": approve,
    "/elevations": elevate,
    "/pending": list_pending,
}


def handle(deps: Deps, request: Request) -> Reply:
    """One POST. Every path through here writes exactly one decision line (or answers 500)."""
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
    audit = AuditLog(config.audit_path, config.receipt_key, Anchoring(path=config.anchor_path))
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
    )
    audit.append(bundle_line(new_draft(deps).stamp, ok=bundle is not None, reason=reason))
    return deps
