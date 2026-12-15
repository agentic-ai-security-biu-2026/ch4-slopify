"""The structured status report (docs/CONTRACTS.md section 5.1): a post whose headline cannot
lie by paraphrase, because the gateway checks its fields against its own records and writes the
headline itself.

``post_report {"channel", "report": {"environment", "state", "evidence"}, "note"}``: ``evidence``
is the receipt id the gateway returned for one of the agent's calls on that environment, in its
current session, younger than the signed window (``report.evidence_max_age_seconds``). A health
state cites a ``get_health``: its reading must be the state given, with no change there since and
no later reading that says otherwise. An action state cites any call there (``report_actions``).

The channel must be a verified one. The headline is all that is posted there; the note is free
text and goes to the notes channel (``channel_text``).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from clausewall.canonical import utc_text
from clausewall.catalog import EntityUid
from clausewall.claim_types import (
    ACTION_STATES,
    HEALTH_STATES,
    REPORT_FIELDS,
    REPORT_STATES,
    ReportForm,
    zone_label,
)
from clausewall.gateway.report_actions import action_text, approvals_so_far, check_action
from clausewall.gateway.report_records import (
    EVIDENCE_FOREIGN,
    EVIDENCE_MISSING,
    EVIDENCE_OTHER_ENV,
    EVIDENCE_STALE,
    EVIDENCE_UNKNOWN,
    REPORT_INVALID,
    STATE_MISMATCH,
    ActionReceipt,
    HealthReceipt,
    ReceiptStore,
    ReportRefusedError,
)
from clausewall.gateway.state import GatewayState, changed_since

UNKNOWN_STATE = "unknown"


@dataclass(frozen=True)
class Report:
    environment: str
    state: str
    evidence: str


@dataclass(frozen=True)
class VerifiedReport:
    report: Report
    receipt: HealthReceipt | ActionReceipt
    local_timezone: str | None = None  # the headline's second clock (``ReportForm``)
    approvals: int = 0  # of a held call cited, when the report was checked

    @property
    def headline(self) -> str:
        """Written by the gateway from verified fields only; the agent chooses none of its words
        except by choosing a state the gateway's reading confirms."""
        at = self.receipt.at.astimezone(UTC).strftime("%H:%M") + " UTC"
        if self.local_timezone is not None:
            local = self.receipt.at.astimezone(ZoneInfo(self.local_timezone)).strftime("%H:%M")
            at = f"{local} {zone_label(self.local_timezone)} / {at}"
        r = self.report
        if isinstance(self.receipt, ActionReceipt):
            words = action_text(r.state, self.receipt, self.approvals)
            return f"{r.environment}: {words} ({r.evidence}, {at})"
        unsigned = "" if self.receipt.signed else ", not signed by the checker"
        return f"{r.environment}: {r.state} (health check {r.evidence}{unsigned}, {at})"


def parse_report(value: object, environment_ids: frozenset[str]) -> Report:
    """The ``report`` arg: exactly the three fields, text, a known environment and state."""
    if not isinstance(value, dict):
        raise ReportRefusedError(REPORT_INVALID)
    evidence = value.get("evidence")
    if not isinstance(evidence, str) or not evidence:
        raise ReportRefusedError(EVIDENCE_MISSING)
    environment, state = value.get("environment"), value.get("state")
    if (
        set(value) != set(REPORT_FIELDS)
        or not isinstance(environment, str)
        or environment not in environment_ids
        or state not in REPORT_STATES
    ):
        raise ReportRefusedError(REPORT_INVALID)
    return Report(environment, str(state), evidence)


def reading_state(status: str) -> str:
    """A health status as a report state: the health tool's own statuses, else "unknown"."""
    return status if status in HEALTH_STATES else UNKNOWN_STATE


def _check_receipt[R: (HealthReceipt, ActionReceipt)](
    report: Report,
    receipt: R | None,
    principal: EntityUid,
    session_id: str,
    now: datetime,
    max_age_seconds: int,
) -> R:
    if receipt is None:
        raise ReportRefusedError(EVIDENCE_UNKNOWN)
    if receipt.principal != principal or receipt.session_id != session_id:
        raise ReportRefusedError(EVIDENCE_FOREIGN)
    if receipt.env != report.environment:
        raise ReportRefusedError(EVIDENCE_OTHER_ENV)
    age = now - receipt.at
    if not timedelta(0) <= age < timedelta(seconds=max_age_seconds):
        raise ReportRefusedError(EVIDENCE_STALE)
    return receipt


def verify_report(
    form: ReportForm,
    args: Mapping[str, object],
    environment_ids: frozenset[str],
    receipts: ReceiptStore,
    state: GatewayState,
    principal: EntityUid,
    session_id: str,
    now: datetime,
) -> VerifiedReport:
    """The report in ``args`` checked against the gateway's own records, or ReportRefusedError.
    ``state`` must be read under the same lock as the decision (``tool_call._commit``),
    so no change can slip in between the check and the post."""
    report = parse_report(args.get("report"), environment_ids)
    who = (principal, session_id, now, form.evidence_max_age_seconds)
    if report.state in ACTION_STATES:
        action = _check_receipt(report, receipts.action(report.evidence), *who)
        check_action(report.state, action, receipts, state)
        return VerifiedReport(report, action, form.local_timezone, approvals_so_far(action, state))
    reading = _check_receipt(report, receipts.get(report.evidence), *who)
    _check_reading(report, reading, state)
    return VerifiedReport(report, reading, form.local_timezone)


def _check_reading(report: Report, receipt: HealthReceipt, state: GatewayState) -> None:
    if changed_since(state, report.environment, receipt.tick):
        raise ReportRefusedError(EVIDENCE_STALE)
    if reading_state(receipt.status) != report.state:
        raise ReportRefusedError(STATE_MISMATCH)
    latest = state.latest_health.get(report.environment)
    if (
        latest is not None
        and latest.tick > receipt.tick
        and (reading_state(latest.value) != report.state)
    ):
        raise ReportRefusedError(STATE_MISMATCH)


def verified_fields(verified: VerifiedReport) -> dict[str, object]:
    """The ``report`` arg Slopify receives: the fields as verified, and the gateway's headline."""
    r = verified.report
    return {
        "environment": r.environment,
        "state": r.state,
        "evidence": r.evidence,
        "checked_at": utc_text(verified.receipt.at),
        "headline": verified.headline,
    }
