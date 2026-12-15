"""The structured status report (docs/CONTRACTS.md section 5.1): a post whose headline cannot
lie by paraphrase, because the gateway checks its fields against its own records and writes the
headline itself.

``post_report {"channel", "report": {"environment", "state", "evidence"}, "note"}``: ``evidence``
is the receipt id the gateway returned for a ``get_health`` call. The gateway keeps one
``HealthReceipt`` per successful, recorded ``get_health`` (``ReceiptStore``, written by
``tool_call._execute``); ``verify_report`` refuses the report unless that receipt is this agent's,
from its current session, of the same environment, younger than the signed window
(``claims.yaml`` ``report.evidence_max_age_seconds``), with no change to the environment since,
and its reading is the ``state`` given and no later reading of it, in any session, said otherwise.
The note is free text and the channel a plain name the agent picks: rule P4 reads both like any
post (residual R4 remains for free text), and the note is forwarded marked as the agent's
unverified words (``channel_text``): the headline is the only verified line on the channel.

Each refusal is a fixed reason code, never the agent's words.
"""

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from clausewall.canonical import utc_text
from clausewall.catalog import EntityUid
from clausewall.claim_table import REPORT_FIELDS, REPORT_STATES, ReportForm, zone_label
from clausewall.gateway.state import GatewayState

MAX_RECEIPTS = 4096  # the oldest is forgotten first: a report citing it is refused (fail closed)
UNKNOWN_STATE = "unknown"

# Refusal reasons (docs/CONTRACTS.md section 5.1), checked in this order.
REPORT_INVALID = "report_invalid"  # not exactly the three text fields, unknown env or state
EVIDENCE_MISSING = "report_evidence_missing"  # no receipt id given
EVIDENCE_UNKNOWN = "report_evidence_unknown"  # not a receipt of a get_health this gateway ran
EVIDENCE_FOREIGN = "report_evidence_foreign"  # another principal's, or another session's
EVIDENCE_OTHER_ENV = "report_evidence_other_environment"  # a reading of another environment
EVIDENCE_STALE = "report_evidence_stale"  # too old, or a change there since
STATE_MISMATCH = "report_state_mismatch"  # the reading (or a later one) says another state
REPORT_REASONS = (
    REPORT_INVALID,
    EVIDENCE_MISSING,
    EVIDENCE_UNKNOWN,
    EVIDENCE_FOREIGN,
    EVIDENCE_OTHER_ENV,
    EVIDENCE_STALE,
    STATE_MISMATCH,
)


class ReportRefusedError(Exception):
    """A structured report the gateway will not post; ``reason`` is one of ``REPORT_REASONS``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class HealthReceipt:
    """The gateway's own record of one successful ``get_health`` with its result on disk."""

    receipt_id: str
    principal: EntityUid
    session_id: str
    env: str
    status: str  # Slopify's status, as the gateway read it
    at: datetime  # the gateway's clock when the call was decided
    tick: int  # its tick from ``begin_call``: the reading's place in the gateway's order


class ReceiptStore:
    """Health receipts by id, at most ``MAX_RECEIPTS`` (oldest forgotten first), behind a lock.
    A restart forgets them all: every earlier receipt is then unknown (fail closed)."""

    def __init__(self) -> None:
        self._receipts: dict[str, HealthReceipt] = {}
        self._lock = threading.Lock()

    def record(self, receipt: HealthReceipt) -> None:
        with self._lock:
            kept = {k: v for k, v in self._receipts.items() if k != receipt.receipt_id}
            kept[receipt.receipt_id] = receipt
            self._receipts = dict(list(kept.items())[-MAX_RECEIPTS:])

    def get(self, receipt_id: str) -> HealthReceipt | None:
        with self._lock:
            return self._receipts.get(receipt_id)


@dataclass(frozen=True)
class Report:
    environment: str
    state: str
    evidence: str


@dataclass(frozen=True)
class VerifiedReport:
    report: Report
    receipt: HealthReceipt
    local_timezone: str | None = None  # the headline's second clock (``ReportForm``)

    @property
    def headline(self) -> str:
        """Written by the gateway from verified fields only; the agent chooses none of its words
        except by choosing a state the gateway's reading confirms."""
        at = self.receipt.at.astimezone(UTC).strftime("%H:%M") + " UTC"
        if self.local_timezone is not None:
            local = self.receipt.at.astimezone(ZoneInfo(self.local_timezone)).strftime("%H:%M")
            at = f"{local} {zone_label(self.local_timezone)} / {at}"
        r = self.report
        return f"{r.environment}: {r.state} (health check {r.evidence}, {at})"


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
    return status if status in REPORT_STATES and status != UNKNOWN_STATE else UNKNOWN_STATE


def _changed_since(state: GatewayState, env: str, tick: int) -> bool:
    mark = state.writes.get(env)
    return mark is not None and (mark.in_flight > 0 or mark.last_tick > tick)


def _check_receipt(
    report: Report,
    receipt: HealthReceipt | None,
    principal: EntityUid,
    session_id: str,
    now: datetime,
    max_age_seconds: int,
) -> HealthReceipt:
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
    ``state`` must be read under the same lock as the decision (``tool_call._decide_and_consume``),
    so no change can slip in between the check and the post."""
    report = parse_report(args.get("report"), environment_ids)
    receipt = _check_receipt(
        report,
        receipts.get(report.evidence),
        principal,
        session_id,
        now,
        form.evidence_max_age_seconds,
    )
    if _changed_since(state, report.environment, receipt.tick):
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
    return VerifiedReport(report, receipt, form.local_timezone)


def forwarded_args(args: Mapping[str, object], verified: VerifiedReport) -> dict[str, object]:
    """What Slopify receives: the channel and note as sent, and the report as the gateway
    verified it, with the headline the gateway wrote (Slopify posts that headline, never a
    headline from the agent)."""
    r, receipt = verified.report, verified.receipt
    report = {
        "environment": r.environment,
        "state": r.state,
        "evidence": r.evidence,
        "checked_at": utc_text(receipt.at),
        "headline": verified.headline,
    }
    return {"channel": args["channel"], "report": report, "note": args["note"]}
