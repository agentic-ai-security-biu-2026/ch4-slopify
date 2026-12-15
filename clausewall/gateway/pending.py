"""What a held request is, shown to the engineers who decide on it (docs/CONTRACTS.md 2.3, 2.7).

``held_call`` builds the record when a call is held; ``held_record`` is its JSON form, the same in
``POST /pending`` (the listing an engineer reads before approving) and in the approval reply.
Every field is the gateway's own: the tool and environment it validated against the catalog and
the inventory, the tier from the bundle, the args it hashed. Nothing the agent says about the
call (a status post, a chat message) is in it. The args are agent-chosen text, so they are shown
as ASCII-only canonical JSON (no terminal escapes, no right-to-left overrides). Args longer than
``MAX_ARGS_CHARS`` are never cut silently: the record shows their head and tail around an explicit
"...(N chars omitted)..." marker, says how many characters are not shown, and ``args_sha256``
covers the whole. A SQL call the gateway evaluates as another tool (CONTRACTS.md 6.1) says so
(``evaluated_as``, ``evaluated_because``: "DELETE with no WHERE"), so a destructive statement
padded out of view still reads as what it is.
"""

import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from secrets import token_hex

from clausewall.bundle import ENTITIES, MANIFEST, Bundle
from clausewall.canonical import sha256_hex, sha256_json, utc_text
from clausewall.catalog import NAMESPACE, PLATFORM, EntityUid, entity_string
from clausewall.gateway import failure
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
    current_session,
    pending_newest_first,
    pending_request,
)

ENGINEER_TYPE = f"{NAMESPACE}::Engineer"
AGENT_TYPE = f"{NAMESPACE}::Agent"
ENVIRONMENT_TYPE = f"{NAMESPACE}::Environment"
LIST_TOOL = "list_pending"
MAX_ARGS_CHARS = 2000
HEAD_CHARS = 1200  # shown before the omission marker of longer args
TAIL_CHARS = 600  # shown after it
MAX_LISTED = 50
OMITTED = "...({count} chars omitted)..."


def args_text(args: Mapping[str, object]) -> str:
    """ASCII-only canonical JSON of ``args``: what an engineer reads."""
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def args_preview(args: Mapping[str, object], text: str | None = None) -> tuple[str, int]:
    """``text`` (default: ``args_text(args)``) and how many of its characters are not shown: all
    of it if at most ``MAX_ARGS_CHARS`` long, else its first ``HEAD_CHARS`` and last
    ``TAIL_CHARS`` around an explicit ``OMITTED`` marker."""
    text = args_text(args) if text is None else text
    if len(text) <= MAX_ARGS_CHARS:
        return text, 0
    omitted = len(text) - HEAD_CHARS - TAIL_CHARS
    return text[:HEAD_CHARS] + OMITTED.format(count=omitted) + text[-TAIL_CHARS:], omitted


def held_call(
    principal: EntityUid,
    tool: str,
    resource: EntityUid,
    args: Mapping[str, object],
    tiers: Mapping[str, str],
    decision: Decision,
    now: datetime,
    evaluated_as: str | None = None,
    evaluated_because: str | None = None,
) -> HeldCall:
    """The record of a held call; ``evaluated_as`` only when it differs from ``tool``; the whole
    args kept apart only when the preview cut them."""
    full = args_text(args)
    preview, omitted = args_preview(args, full)
    tier = tiers.get(resource.id) if resource.type == ENVIRONMENT_TYPE else None
    return HeldCall(
        requester=entity_string(principal),
        tool=tool,
        resource=entity_string(resource),
        tier=tier,
        args=preview,
        args_truncated=omitted > 0,
        args_sha256=sha256_json(dict(args)),
        held_at=now,
        policy_ids=decision.policy_ids,
        clauses=decision.clauses,
        evaluated_as=evaluated_as if evaluated_as != tool else None,
        evaluated_because=evaluated_because if evaluated_as not in (None, tool) else None,
        args_omitted_chars=omitted,
        args_full=full if omitted else "",
        nonce=token_hex(16),  # a fresh one at every hold: an approval signs it
    )


def held_record(request_id: str, pending: Pending, full: bool = False) -> dict[str, object]:
    """The record an engineer reads; with ``full``, the whole args (never cut)."""
    held = pending.held
    args = held.args_full if full and held.args_full else held.args
    cut = held.args_truncated and args == held.args
    kind, _, name = held.resource.partition("::")
    environment = name if f"{NAMESPACE}::{kind}" == ENVIRONMENT_TYPE else None
    return {
        "request_id": request_id,
        "requester": held.requester,
        "tool": held.tool,
        "evaluated_as": held.evaluated_as,
        "evaluated_because": held.evaluated_because,
        "resource": held.resource,
        "environment": environment,
        "tier": held.tier,
        "args": args,
        "args_truncated": cut,
        "args_omitted_chars": held.args_omitted_chars if cut else 0,
        "args_sha256": held.args_sha256,
        "nonce": held.nonce,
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
    except Exception as exc:  # unreadable or unexpected shape: no tiers, never a crash
        failure.report(f"reading tiers from {bundle_dir / ENTITIES}", exc)
        return {}


def _body_of(payload: Payload) -> dict[str, object] | None:
    """The lookup asked for (what ``args_sha256`` covers), or None when it is malformed: ``{}``,
    ``{"request_id"[, "full"]}`` or ``{"agent"}``, nothing else."""
    body = {k: payload[k] for k in ("request_id", "full", "agent") if k in payload}
    full, agent = body.get("full"), body.get("agent")
    if full not in (None, True, False) or (full is True and "request_id" not in body):
        return None
    if agent is not None and (not isinstance(agent, str) or len(body) != 1):
        return None
    return body


def _agent_session(
    state: GatewayState, bundle: Bundle, agent_id: str
) -> tuple[Decision, dict[str, object]]:
    """``{"agent"}``: the agent's current session, what an elevation signs (POST /elevations)."""
    agent = EntityUid(type=AGENT_TYPE, id=agent_id)
    session_id = current_session(state, agent) if agent in bundle.principals else None
    if agent not in bundle.principals:
        return deny("unknown_principal"), {}
    if session_id is None:
        return deny("no_active_session"), {}
    return ALLOW, {"agent": agent_id, "session_id": session_id}


def _admit(bundle: Bundle, principal: EntityUid, body: dict[str, object] | None) -> None:
    """Who may read the queue, and in what shape; raises DeniedError."""
    if principal.type != ENGINEER_TYPE:
        raise DeniedError(deny("engineers_only"))
    if principal not in bundle.principals:
        raise DeniedError(deny("unknown_principal"))
    if body is None:
        raise DeniedError(deny("bad_pending_request"))


Listed = tuple[tuple[str, Pending], ...]


def _lookup(
    state: GatewayState, bundle: Bundle, body: Mapping[str, object]
) -> tuple[Decision, Listed, dict[str, object]]:
    """What the lookup ``body`` finds: an agent's session, the newest held requests, or one."""
    agent, request_id = body.get("agent"), body.get("request_id")
    if isinstance(agent, str):
        decision, extra = _agent_session(state, bundle, agent)
        return decision, (), extra
    if request_id is None:
        return ALLOW, pending_newest_first(state)[:MAX_LISTED], {}
    found = pending_request(state, request_id) if isinstance(request_id, str) else None
    if found is None:
        return deny("unknown_request"), (), {}
    return ALLOW, ((str(request_id), found),), {}


def list_pending(
    deps: Deps, draft: Draft, principal: EntityUid, payload: Payload, request: Request
) -> Reply:
    """``POST /pending``: engineers read what is held (newest first, at most ``MAX_LISTED``), or
    one request with ``{"request_id"}``. Audited like every POST: one decision line, tool
    ``list_pending``. Agents are refused: the queue is the engineers' view, not the agent's.
    The reply names the engineer looking (``viewer``), the gateway's time (``gateway_time``) and
    the bundle it runs (``bundle_sha256``): an approval signs all three, and each held record's
    ``nonce`` (``POST /approvals``, ``clausewall.signing``).
    ``{"request_id", "full": true}`` shows that one request's args whole, however long.
    ``{"agent"}`` names that agent's current session instead, for an elevation to sign."""
    body = _body_of(payload)
    draft = replace(
        draft,
        tool=LIST_TOOL,
        resource=entity_string(PLATFORM),
        args_sha256=hash_or_none(dict(payload) if body is None else body),
    )
    try:
        bundle = valid_bundle(deps)
        draft, now = request_clock(deps, draft, request)
        _admit(bundle, principal, body)
    except DeniedError as refusal:
        return refuse(deps, draft, refusal.decision)
    lookup = body if body is not None else {}

    def step(state: GatewayState) -> tuple[GatewayState, Reply]:
        decision, listed, extra = _lookup(state, bundle, lookup)
        write_decision(deps, draft, decision)
        if decision.outcome != "allow":
            return state, denial_reply(draft, decision)
        full = lookup.get("full") is True
        records = [held_record(rid, pending, full) for rid, pending in listed]
        reply = {"ok": True, "decision": "allow", "receipt_id": draft.receipt_id}
        # who is looking, the gateway's time and bundle: what a signature names (clausewall.signing)
        seen = {
            "viewer": principal.id,
            "gateway_time": utc_text(now),
            "bundle_sha256": bundle.sha256,
        }
        return state, Reply(200, {**reply, **seen, **extra, "requests": records})

    try:
        return deps.store.update(step)
    except AuditError:
        return AUDIT_UNAVAILABLE
