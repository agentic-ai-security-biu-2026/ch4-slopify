"""What a held request is, shown to the engineers who decide on it (docs/CONTRACTS.md 2.3, 2.7).

``held_call`` builds the record when a call is held; ``held_record`` is its JSON form, the same in
``POST /pending`` (the listing an engineer reads before approving) and in the approval reply.
Every field is the gateway's own: the tool and environment it validated against the catalog and
the inventory, the tier from the bundle, the args it hashed. Nothing the agent says about the
call (a status post, a chat message) is in it. The args are agent-chosen text, so they are shown
as ASCII-only canonical JSON (no terminal escapes, no right-to-left overrides) cut to
``MAX_ARGS_CHARS``; ``args_sha256`` covers the whole.
"""

import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from clausewall.bundle import ENTITIES, MANIFEST, Bundle
from clausewall.canonical import sha256_hex, sha256_json, utc_text
from clausewall.catalog import NAMESPACE, PLATFORM, EntityUid, entity_string
from clausewall.gateway.audit import AuditError
from clausewall.gateway.engine import Decision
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
    pending_newest_first,
    pending_request,
)

ENGINEER_TYPE = f"{NAMESPACE}::Engineer"
ENVIRONMENT_TYPE = f"{NAMESPACE}::Environment"
LIST_TOOL = "list_pending"
MAX_ARGS_CHARS = 400
MAX_LISTED = 50
TRUNCATED = "..."


def args_preview(args: Mapping[str, object]) -> tuple[str, bool]:
    """ASCII-only canonical JSON of ``args``, at most ``MAX_ARGS_CHARS`` long."""
    text = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if len(text) <= MAX_ARGS_CHARS:
        return text, False
    return text[: MAX_ARGS_CHARS - len(TRUNCATED)] + TRUNCATED, True


def held_call(
    principal: EntityUid,
    tool: str,
    resource: EntityUid,
    args: Mapping[str, object],
    tiers: Mapping[str, str],
    decision: Decision,
    now: datetime,
) -> HeldCall:
    preview, truncated = args_preview(args)
    tier = tiers.get(resource.id) if resource.type == ENVIRONMENT_TYPE else None
    return HeldCall(
        requester=entity_string(principal),
        tool=tool,
        resource=entity_string(resource),
        tier=tier,
        args=preview,
        args_truncated=truncated,
        args_sha256=sha256_json(dict(args)),
        held_at=now,
        policy_ids=decision.policy_ids,
        clauses=decision.clauses,
    )


def held_record(request_id: str, pending: Pending) -> dict[str, object]:
    held = pending.held
    kind, _, name = held.resource.partition("::")
    environment = name if f"{NAMESPACE}::{kind}" == ENVIRONMENT_TYPE else None
    return {
        "request_id": request_id,
        "requester": held.requester,
        "tool": held.tool,
        "resource": held.resource,
        "environment": environment,
        "tier": held.tier,
        "args": held.args,
        "args_truncated": held.args_truncated,
        "args_sha256": held.args_sha256,
        "held_at": utc_text(held.held_at),
        "policy_ids": list(held.policy_ids),
        "clauses": list(held.clauses),
        "approved_by": sorted({a.approver.id for a in pending.approvals}),
        "approved_at": _latest_approvals(pending),
    }


def _latest_approvals(pending: Pending) -> dict[str, str]:
    """Engineer id -> time of their latest approval. Shown so an engineer can tell an approval
    that has aged out (the policy counts only fresh ones) from one that still counts."""
    latest: dict[str, datetime] = {}
    for approval in pending.approvals:
        seen = latest.get(approval.approver.id)
        if seen is None or approval.issued_at > seen:
            latest[approval.approver.id] = approval.issued_at
    return {engineer: utc_text(at) for engineer, at in sorted(latest.items())}


def read_tiers(bundle_dir: Path, bundle: Bundle | None) -> Mapping[str, str]:
    """Environment id -> tier, read from the bundle's ``entities.json`` only if the manifest is
    the loaded bundle's and the file still has the manifest's hash; else empty (tiers then show
    as unknown, nothing else depends on them)."""
    if bundle is None:
        return {}
    try:
        manifest = json.loads((bundle_dir / MANIFEST).read_bytes())
        raw = (bundle_dir / ENTITIES).read_bytes()
        if sha256_json(manifest) != bundle.sha256 or sha256_hex(raw) != manifest["files"][ENTITIES]:
            return {}
        return {
            str(entity["uid"]["id"]): str(entity["attrs"]["tier"])
            for entity in json.loads(raw)
            if entity["uid"]["type"] == ENVIRONMENT_TYPE
        }
    except Exception:  # unreadable or unexpected shape: no tiers, never a crash
        return {}


def list_pending(
    deps: Deps, draft: Draft, principal: EntityUid, payload: Payload, request: Request
) -> Reply:
    """``POST /pending``: engineers read what is held (newest first, at most ``MAX_LISTED``), or
    one request with ``{"request_id"}``. Audited like every POST: one decision line, tool
    ``list_pending``. Agents are refused: the queue is the engineers' view, not the agent's."""
    request_id = payload.get("request_id")
    body = {} if request_id is None else {"request_id": request_id}
    draft = replace(
        draft,
        tool=LIST_TOOL,
        resource=entity_string(PLATFORM),
        args_sha256=hash_or_none(body),
    )
    try:
        bundle = valid_bundle(deps)
        draft, _ = request_clock(deps, draft, request)
        if principal.type != ENGINEER_TYPE:
            raise DeniedError(deny("engineers_only"))
        if principal not in bundle.principals:
            raise DeniedError(deny("unknown_principal"))
    except DeniedError as refusal:
        return refuse(deps, draft, refusal.decision)

    def step(state: GatewayState) -> tuple[GatewayState, Reply]:
        if request_id is None:
            listed = pending_newest_first(state)[:MAX_LISTED]
            decision = ALLOW
        else:
            found = pending_request(state, request_id) if isinstance(request_id, str) else None
            listed = () if found is None else ((str(request_id), found),)
            decision = ALLOW if found is not None else deny("unknown_request")
        write_decision(deps, draft, decision)
        if decision.outcome != "allow":
            return state, denial_reply(draft, decision)
        records = [held_record(rid, pending) for rid, pending in listed]
        reply = {"ok": True, "decision": "allow", "receipt_id": draft.receipt_id}
        return state, Reply(200, {**reply, "requests": records})

    try:
        return deps.store.update(step)
    except AuditError:
        return AUDIT_UNAVAILABLE
