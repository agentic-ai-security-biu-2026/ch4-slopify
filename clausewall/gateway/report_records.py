"""What a structured report may cite (docs/CONTRACTS.md section 5.1): the gateway's own record of
each call it decided on an environment, by receipt id, and the reasons a report is refused.

Records live in memory, at most ``MAX_RECEIPTS`` of each kind, the oldest forgotten first; a
restart forgets them all. A report citing a forgotten one is refused (fail closed).
"""

import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from clausewall.catalog import EntityUid

MAX_RECEIPTS = 4096

# Refusal reasons, checked in this order. Fixed codes, never the agent's words.
REPORT_CHANNEL = "report_channel_unverified"  # not one of the signed verified channels
REPORT_INVALID = "report_invalid"  # not exactly the three text fields, unknown env or state
EVIDENCE_MISSING = "report_evidence_missing"  # no receipt id given
EVIDENCE_UNKNOWN = "report_evidence_unknown"  # no such receipt of the kind the state needs
EVIDENCE_FOREIGN = "report_evidence_foreign"  # another principal's, or another session's
EVIDENCE_OTHER_ENV = "report_evidence_other_environment"  # about another environment
EVIDENCE_STALE = "report_evidence_stale"  # too old, or overtaken by a later event
STATE_MISMATCH = "report_state_mismatch"  # the record (or a later one) says another state

Outcome = Literal["ran", "refused", "held"]


class ReportRefusedError(Exception):
    """A structured report the gateway will not post; ``reason`` is one of the codes above."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class HealthReceipt:
    """One successful ``get_health`` with its result on disk."""

    receipt_id: str
    principal: EntityUid
    session_id: str
    env: str
    status: str  # the reading as ``attesting.judge`` made it
    at: datetime  # the gateway's clock when the call was decided
    tick: int  # its tick from ``begin_call``: the reading's place in the gateway's order
    signed: bool = False  # the status is the checker's own, signed


@dataclass(frozen=True)
class ActionReceipt:
    """One call on an environment as the gateway decided it: ran (successfully, with its result
    on disk), refused, or held for approval."""

    receipt_id: str
    principal: EntityUid
    session_id: str
    env: str
    tool: str  # catalog names only
    evaluated_as: str
    outcome: Outcome
    at: datetime
    request_id: str
    writes: bool = False
    grounds: tuple[str, ...] = ()  # refused: the clause ids, or the gateway's reason code
    only_elevation_missing: bool = False  # refused, and a fresh elevation would have changed it

    def same_step(self, other: "ActionReceipt") -> bool:
        return (self.principal, self.env, self.tool) == (other.principal, other.env, other.tool)


class ReceiptStore:
    """Receipts by id, in the order recorded, behind a lock."""

    def __init__(self) -> None:
        self._health: dict[str, HealthReceipt] = {}
        self._actions: dict[str, ActionReceipt] = {}
        self._lock = threading.Lock()

    def record(self, receipt: HealthReceipt) -> None:
        with self._lock:
            self._health = _with(self._health, receipt.receipt_id, receipt)

    def record_action(self, receipt: ActionReceipt) -> None:
        with self._lock:
            self._actions = _with(self._actions, receipt.receipt_id, receipt)

    def get(self, receipt_id: str) -> HealthReceipt | None:
        with self._lock:
            return self._health.get(receipt_id)

    def action(self, receipt_id: str) -> ActionReceipt | None:
        with self._lock:
            return self._actions.get(receipt_id)

    def actions_after(self, receipt: ActionReceipt) -> tuple[ActionReceipt, ...]:
        """Every call recorded after ``receipt``."""
        with self._lock:
            recorded = tuple(self._actions.values())
        if receipt not in recorded:  # forgotten meanwhile
            raise ReportRefusedError(EVIDENCE_UNKNOWN)
        return recorded[recorded.index(receipt) + 1 :]


def _with[T](records: dict[str, T], key: str, value: T) -> dict[str, T]:
    kept = {k: v for k, v in records.items() if k != key}
    return dict([*kept.items(), (key, value)][-MAX_RECEIPTS:])
