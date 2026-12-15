"""What a decided call leaves behind: the observations in its result (rules P3b and P4) and the
receipts a structured report may cite (docs/CONTRACTS.md sections 5 and 5.1). Nothing here decides.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from clausewall.bundle import Bundle
from clausewall.catalog import CallTarget, EntityUid
from clausewall.claim_types import HEALTH_TOOL
from clausewall.gateway.attesting import Judged
from clausewall.gateway.engine import Decision
from clausewall.gateway.facts import (
    call_environment,
    config_sha256,
    request_id,
    writes_environment,
)
from clausewall.gateway.pipeline import Deps, Draft
from clausewall.gateway.report_records import ActionReceipt, HealthReceipt, Outcome
from clausewall.gateway.state import PLATFORM_TARGET, CallEnd
from clausewall.gateway.upstream import BackendReply

DESTRUCTIVE_GROUP = "Destructive"


@dataclass(frozen=True)
class Call:
    """A tool call that passed steps 3-7."""

    bundle: Bundle
    principal: EntityUid
    session_id: str
    tool: str
    args: dict[str, object]
    target: CallTarget
    now: datetime
    evaluated_as: str  # the catalog tool Cedar evaluated it as (``sql_reading``); usually ``tool``
    evaluated_because: str | None = None  # the SQL keyword(s) that made it ``evaluated_as``
    # what the backend receives instead of ``args``: a post as the gateway routes it
    # (``channel_text``); None: ``args`` as sent
    backend_args: Mapping[str, object] | None = None

    @property
    def request_id(self) -> str:
        return request_id(self.principal, self.tool, self.args)


def replaces_environment(call: Call) -> bool:
    """A destructive tool of its own: it may leave any config, or none, behind."""
    catalog = call.bundle.catalog
    return DESTRUCTIVE_GROUP in catalog.group_closure(catalog.tools[call.tool].group)


def call_end(call: Call, env: str, writes: bool, started: int, reply: BackendReply,
              recorded: bool, judged: Judged) -> CallEnd:  # fmt: skip
    catalog = call.bundle.catalog
    return CallEnd(
        tool=call.tool,
        env=env,
        started=started,
        writes=writes,
        ok=reply.ok and recorded,
        config_sha256=config_sha256(catalog, call.tool, call.args) or None,
        checks_passed=judged.passed,
        health=tuple((name, reading.status) for name, reading in judged.readings.items()),
        running_config=judged.running,
        unanswered=reply.result_sha256 is None and not reply.ok,
        replaces_config=replaces_environment(call),
        other_configs=judged.other_configs,
    )


def _record_action(
    deps: Deps, draft: Draft, call: Call, outcome: Outcome, grounds: tuple[str, ...] = (),
    only_elevation_missing: bool = False,
) -> None:  # fmt: skip
    """What an action state of a later report may cite; a call on the platform is about no
    environment, so no report can."""
    catalog = call.bundle.catalog
    env = call_environment(catalog, call.tool, call.args)
    if env == PLATFORM_TARGET:
        return
    writes = any(writes_environment(catalog, t) for t in (call.tool, call.evaluated_as))
    deps.receipts.record_action(
        ActionReceipt(
            draft.receipt_id, call.principal, call.session_id, env, call.tool, call.evaluated_as,
            outcome, call.now, call.request_id, writes, grounds, only_elevation_missing,
        )
    )  # fmt: skip


def record_decided(
    deps: Deps, draft: Draft, call: Call, decision: Decision, only_elevation_missing: bool = False
) -> None:
    """A refused or held call whose decision line is on disk."""
    outcome: Outcome = "held" if decision.outcome == "require_approval" else "refused"
    grounds = decision.clauses or (decision.reason or "",)
    _record_action(deps, draft, call, outcome, grounds, only_elevation_missing)


def record_evidence(deps: Deps, draft: Draft, call: Call, end: CallEnd, judged: Judged) -> None:
    if end.ok and not end.unconfirmed:
        _record_action(deps, draft, call, "ran")
    reading = judged.readings.get(end.env)
    if end.ok and call.tool == HEALTH_TOOL and reading is not None:
        deps.receipts.record(
            HealthReceipt(
                draft.receipt_id, call.principal, call.session_id, end.env, reading.status,
                call.now, end.started, reading.signed,
            )
        )  # fmt: skip
