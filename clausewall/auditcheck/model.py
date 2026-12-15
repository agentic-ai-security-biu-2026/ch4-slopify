"""What the audit checker reports, and the parsed lines it works on."""

from dataclasses import dataclass
from datetime import datetime

from clausewall.canonical import parse_utc_text

LOG_RULE = "log"  # the log itself does not verify: nothing in it is trusted
STRUCTURE_RULE = "structure"  # a promise of the audit contract (section 11) is broken

Line = dict[str, object]


class AuditCheckInputError(ValueError):
    """The log, the bundle or the evidence cannot be read or do not belong together."""


@dataclass(frozen=True)
class Violation:
    rule: str  # clause id such as "P1"; "log" for a broken chain; "structure" for the contract
    line: int  # 1-based line of the log
    detail: str


@dataclass(frozen=True)
class CheckReport:
    violations: tuple[Violation, ...]
    checked: int  # executed tool calls that were re-checked
    unchecked: tuple[str, ...]  # what could NOT be re-derived from the log, in plain words
    ok: bool  # no violations (unchecked items do not make it false, but must be listed)
    notes: tuple[str, ...] = ()  # not violations, but worth a reader's attention


@dataclass(frozen=True)
class Entry:
    """One verified log line with its 1-based number and its parsed time (None if malformed)."""

    number: int
    line: Line
    at: datetime | None

    def get(self, key: str) -> object:
        return self.line.get(key)

    def text(self, key: str) -> str | None:
        value = self.line.get(key)
        return value if isinstance(value, str) else None


def parse_time(value: object) -> datetime | None:
    """A ``YYYY-MM-DDTHH:MM:SSZ`` text as an aware datetime, else None."""
    if not isinstance(value, str):
        return None
    try:
        return parse_utc_text(value)
    except ValueError:
        return None


def entity_id(uid: str | None) -> str | None:
    """``Engineer::alice`` -> ``alice``."""
    return None if uid is None else uid.rpartition("::")[2]


def entity_type(uid: str | None) -> str | None:
    """``Engineer::alice`` -> ``Engineer``; None when there is no ``::``."""
    if uid is None or "::" not in uid:
        return None
    return uid.partition("::")[0]
