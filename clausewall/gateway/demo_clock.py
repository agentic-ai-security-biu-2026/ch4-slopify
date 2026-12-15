"""``POST /demo/clock``: the operator sets the gateway's simulated time (docs/CONTRACTS.md 4).

Only when ``CLAUSEWALL_DEMO_CLOCK_TOKEN`` is set, and only with that token: no principal in
``CLAUSEWALL_TOKENS`` (the agent included) can move the clock. The time is frozen at the value
set until the next set; setting it backwards is allowed (a replay starts over). Each attempt is
one ``decision`` line; an allowed set is stamped with the new time, in the same state update.
"""

import hmac
import re
from dataclasses import replace
from datetime import datetime

from clausewall.canonical import parse_utc_text, utc_text
from clausewall.catalog import entity_string
from clausewall.gateway.audit import AuditError, Stamp
from clausewall.gateway.config import token_digest
from clausewall.gateway.pipeline import (
    ALLOW,
    AUDIT_UNAVAILABLE,
    BEARER,
    DeniedError,
    Deps,
    Draft,
    Reply,
    Request,
    authenticate,
    deny,
    hash_or_none,
    new_draft,
    parse_object,
    refuse,
    refuse_time_header,
    write_decision,
)
from clausewall.gateway.state import GatewayState, set_simulated_now

PATH = "/demo/clock"
OPERATOR = "Operator::demo-clock"
TOOL = "set_clock"
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def is_operator(deps: Deps, request: Request) -> bool:
    """Whether the one bearer token sent is the operator's, compared in constant time."""
    values = request.headers.get("authorization", ())
    presented = values[0] if len(values) == 1 else ""
    expected = deps.demo_clock_token
    return (
        expected is not None
        and presented.startswith(BEARER)
        and hmac.compare_digest(expected, token_digest(presented.removeprefix(BEARER)))
    )


def _identify(deps: Deps, draft: Draft, request: Request) -> tuple[Draft, bool]:
    """(draft naming the caller, is it the operator). A principal from ``CLAUSEWALL_TOKENS`` is
    named on the line, so the record shows who tried to move the clock."""
    if is_operator(deps, request):
        return replace(draft, principal=OPERATOR), True
    try:
        return replace(draft, principal=entity_string(authenticate(deps, request))), False
    except DeniedError:
        return draft, False


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        raise DeniedError(deny("bad_simulated_time"))
    try:
        return parse_utc_text(value)
    except ValueError as exc:  # matches the pattern but is no real date
        raise DeniedError(deny("bad_simulated_time")) from exc


def set_clock(deps: Deps, request: Request) -> Reply:
    draft = replace(new_draft(deps), tool=TOOL)
    draft, operator = _identify(deps, draft, request)
    try:
        if not operator:
            raise DeniedError(deny("unauthorized"))
        payload = parse_object(request)
        draft = replace(draft, args_sha256=hash_or_none(payload))
        refuse_time_header(request)
        if payload.keys() != {"now"}:
            raise DeniedError(deny("bad_simulated_time"))
        now = _parse_time(payload["now"])
    except DeniedError as refusal:
        return refuse(deps, draft, refusal.decision)
    stamped = replace(draft, stamp=Stamp(utc_text(now), "simulated", deps.bundle_sha256))

    def step(state: GatewayState) -> tuple[GatewayState, Reply]:
        write_decision(deps, stamped, ALLOW)
        body = {
            "ok": True,
            "decision": "allow",
            "receipt_id": draft.receipt_id,
            "now": utc_text(now),
        }
        return set_simulated_now(state, now), Reply(200, body)

    try:
        return deps.store.update(step)
    except AuditError:
        return AUDIT_UNAVAILABLE
