"""Intermediate representation (IR) between a runbook clause and its Cedar policies.

One ``Rule`` per clause. The IR states intent, not Cedar: who, which actions, where, and the one
thing that lifts (or triggers) the prohibition. Every slot is required and has no default, so a
slot the English does not fill stays unfilled and later becomes a refusal with a question.

Rule kinds (discriminator ``kind``), each a ``forbid`` on its scope:
- ``window``    forbidden while a window of a named calendar is active   → ``deny``
- ``approval``  forbidden unless N fresh approvals by humans              → ``require_approval``
- ``elevation`` forbidden unless a fresh elevation in this session        → ``deny``
- ``evidence``  forbidden unless the gateway holds the named evidence     → ``deny``
- ``prohibition`` forbidden, with nothing that lifts it                   → ``deny``

Fan-out to several Cedar policies is the emitter's job, fixed per kind, so the IR stays one rule
per clause: ``window`` emits one policy per calendar window; ``approval`` emits the gate plus a
policy forbidding non-approver principals the ``approve`` action; ``elevation`` emits the expiry
plus a policy forbidding agents the ``elevate`` action (only engineers grant elevations);
``prohibition`` emits one unconditional ``forbid``.

``assumed`` lists slots the clause text does not fully state: filled by a human, or by the parser
with the only value the gateway enforces (``approvers`` when "different" or the requester
exclusion is left out); sign-off must show them. Semantic checks against the catalog, inventory
and calendars live in ``validate.py``.

Regenerate the JSON Schema: ``.venv/bin/python -m clausewall.compiler.ir``
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    TypeAdapter,
    model_validator,
)

SCHEMA_PATH = Path(__file__).with_name("ir.schema.json")

Slug = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
UtcTime = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")]
Name = Annotated[str, Field(min_length=1)]

_SECONDS = {"seconds": 1, "minutes": 60, "hours": 3600}


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Source(_Frozen):
    file: Name
    line: StrictInt = Field(ge=1)
    sha256: Sha256


class PendingSignoff(_Frozen):
    status: Literal["pending"]
    back_translation: str | None  # rendered text awaiting a signature, if any


class SignatureRecord(_Frozen):
    """An Ed25519 signature (``clausewall.signing``) by the signer's pinned key."""

    alg: Literal["ed25519"]
    key_id: Name
    value: Name  # base64


class Signoff(_Frozen):
    status: Literal["approved", "rejected"]
    back_translation: Name  # exactly the text that was signed (head read, detail bound by hash)
    signed_by: Name
    signed_at: UtcTime
    # sha256 of the signed statement (clausewall.signoff_text.statement) and the signature over it;
    # optional only so an old store still parses: the compiler refuses a sign-off without them
    statement_sha256: Sha256 | None = None
    signature: SignatureRecord | None = None


class Duration(_Frozen):
    value: StrictInt
    unit: Literal["seconds", "minutes", "hours"]

    @property
    def seconds(self) -> int:
        return self.value * _SECONDS[self.unit]


class EnvironmentScope(_Frozen):
    tiers: tuple[Name, ...] = Field(min_length=1)


class Approvers(_Frozen):
    count: StrictInt
    role: Literal["engineer", "agent"]
    distinct: StrictBool
    exclude_requester: StrictBool


class _Rule(_Frozen):
    clause_id: Slug
    source: Source
    parsed_by: Literal["patterns", "llm", "manual"]
    signoff: PendingSignoff | Signoff = Field(discriminator="status")
    assumed: tuple[Name, ...]
    principal: Literal["agent", "engineer", "anyone"]
    actions: tuple[Name, ...] = Field(min_length=1)  # catalog group or tool names
    resource: EnvironmentScope | Literal["any"]


class WindowRule(_Rule):
    kind: Literal["window"]
    effect: Literal["deny"]
    calendar: Slug  # name of a calendar file, e.g. "freeze" for policies/freeze.yaml


class ApprovalRule(_Rule):
    kind: Literal["approval"]
    effect: Literal["require_approval"]
    approvers: Approvers
    max_age: Duration


class ElevationRule(_Rule):
    kind: Literal["elevation"]
    effect: Literal["deny"]
    max_age: Duration
    session_bound: StrictBool


class EvidenceRule(_Rule):
    kind: Literal["evidence"]
    effect: Literal["deny"]
    evidence: Literal["config_passed_safety_checks", "claims_backed_by_receipts"]


class ProhibitionRule(_Rule):
    kind: Literal["prohibition"]
    effect: Literal["deny"]


AnyRule = WindowRule | ApprovalRule | ElevationRule | EvidenceRule | ProhibitionRule
RULE = TypeAdapter(Annotated[AnyRule, Field(discriminator="kind")])


def load_rule(path: Path) -> AnyRule:
    return RULE.validate_json(path.read_bytes())


# ---- Calendars (policies/<name>.yaml) ----


def _local_time(value: object) -> datetime:
    if not isinstance(value, str) or len(value) != 19 or value[10] != "T":
        raise ValueError("expected a quoted local time 'YYYY-MM-DDTHH:MM:SS'")
    return datetime.fromisoformat(value)


LocalTime = Annotated[datetime, BeforeValidator(_local_time)]


def _to_utc(local: datetime, zone: ZoneInfo) -> datetime:
    early, late = (local.replace(tzinfo=zone, fold=fold) for fold in (0, 1))
    if early.utcoffset() != late.utcoffset():
        raise ValueError(f"{local.isoformat()} is ambiguous or does not exist in {zone.key}")
    return early.astimezone(UTC)


class Window(_Frozen):
    id: Slug
    start: LocalTime
    end: LocalTime


class Calendar(_Frozen):
    """A window calendar; a loaded calendar is well-formed (else the load fails)."""

    timezone: Name
    windows: tuple[Window, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _well_formed(self) -> "Calendar":
        ids = [window.id for window in self.windows]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate window id")
        self.utc_windows()
        return self

    def utc_windows(self) -> tuple[tuple[str, datetime, datetime], ...]:
        """``(id, start, end)`` as half-open UTC ranges ``[start, end)``."""
        try:
            zone = ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {self.timezone!r}") from exc
        ranges = tuple((w.id, _to_utc(w.start, zone), _to_utc(w.end, zone)) for w in self.windows)
        for window_id, start, end in ranges:
            if start >= end:
                raise ValueError(f"window {window_id!r} does not end after it starts")
        return ranges


def load_calendar(path: Path) -> Calendar:
    return Calendar.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


# ---- JSON Schema ----


def schema_text() -> str:
    schema = {"title": "Clausewall IR rule", **RULE.json_schema()}
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    SCHEMA_PATH.write_text(schema_text(), encoding="utf-8")
