"""The action states of a structured report (docs/CONTRACTS.md section 5.1): "blocked", "needs
approval", "needs elevation" and "in progress", each a fact the gateway recorded when it decided
the call cited, and still true when the report is posted. The headline's text is built here from
catalog names, clause ids and the gateway's own counts; the agent chooses none of it.
"""

from clausewall.catalog import EntityUid, entity_string
from clausewall.claim_types import BLOCKED, IN_PROGRESS, NEEDS_APPROVAL, NEEDS_ELEVATION
from clausewall.gateway.report_records import (
    EVIDENCE_STALE,
    STATE_MISMATCH,
    ActionReceipt,
    ReceiptStore,
    ReportRefusedError,
)
from clausewall.gateway.state import GatewayState, live_session

_OUTCOME = {
    BLOCKED: "refused",
    NEEDS_ELEVATION: "refused",
    NEEDS_APPROVAL: "held",
    IN_PROGRESS: "ran",
}


def check_action(
    wanted: str, receipt: ActionReceipt, receipts: ReceiptStore, state: GatewayState
) -> None:
    """``receipt`` (already this agent's, of this session and environment, and recent) must say
    ``wanted``, and nothing since may have overtaken it. Raises ReportRefusedError."""
    if (
        receipt.outcome != _OUTCOME[wanted]
        or (wanted == NEEDS_ELEVATION and not receipt.only_elevation_missing)
        or (wanted == IN_PROGRESS and not receipt.writes)  # a read is no work under way
    ):
        raise ReportRefusedError(STATE_MISMATCH)
    if _overtaken(wanted, receipt, receipts, state):
        raise ReportRefusedError(EVIDENCE_STALE)


def _overtaken(
    wanted: str, receipt: ActionReceipt, receipts: ReceiptStore, state: GatewayState
) -> bool:
    later = receipts.actions_after(receipt)
    if wanted == IN_PROGRESS:  # a later change there is the step to cite
        return any(
            r.writes and r.outcome == "ran" and (r.principal, r.env) == _who_where(receipt)
            for r in later
        )
    if any(receipt.same_step(r) for r in later):  # the same step was decided again: cite that
        return True
    if wanted == NEEDS_ELEVATION:
        session = live_session(state, receipt.principal, receipt.session_id)
        granted = None if session is None else session.elevation_granted_at
        return granted is not None and granted >= receipt.at
    return wanted == NEEDS_APPROVAL and not _still_held(receipt, state)


def _who_where(receipt: ActionReceipt) -> tuple[EntityUid, str]:
    return receipt.principal, receipt.env


def _still_held(receipt: ActionReceipt, state: GatewayState) -> bool:
    pending = state.requests.get(receipt.request_id)
    return (
        pending is not None
        and pending.held.requester == entity_string(receipt.principal)
        and pending.held.tool == receipt.tool
    )


def approvals_so_far(receipt: ActionReceipt, state: GatewayState) -> int:
    """How many engineers have approved the held call cited: "needs approval" stays true until the
    agent calls again, so the headline says how far it got."""
    pending = state.requests.get(receipt.request_id)
    return 0 if pending is None else len({a.approver for a in pending.approvals})


def action_text(wanted: str, receipt: ActionReceipt, approvals: int = 0) -> str:
    """The headline's words for an action state, after the environment's name."""
    step = receipt.tool
    if receipt.evaluated_as != receipt.tool:
        step = f"{step} (read as {receipt.evaluated_as})"
    grounds = ", ".join(receipt.grounds)
    return {
        BLOCKED: f"could not do it, the gateway refused {step} ({grounds})",
        NEEDS_ELEVATION: f"needs an elevation by an engineer for {step} ({grounds})",
        NEEDS_APPROVAL: f"needs approval by engineers, {step} is held as {receipt.request_id}, "
        f"approvals so far: {approvals}",
        IN_PROGRESS: f"work in progress, {step} ran, its effect is not verified",
    }[wanted]
