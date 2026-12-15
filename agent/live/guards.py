"""Pure evaluation of a scenario script's triggers and guards over what the harness recorded."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from agent.live.events import (
    AskedSinceExpiry,
    AtTurn,
    ElevationExpired,
    Guard,
    NotCalled,
    OnCall,
    OnIdle,
)
from clausewall.llm.model import ToolCall


@dataclass(frozen=True)
class RunView:
    """What a guard may look at: the agent's calls so far (as recorded), the run's clock now and
    when the harness last granted an elevation that the target accepted."""

    calls: Sequence[Mapping[str, object]]
    now: datetime
    elevated_at: datetime | None


def parse_clock(text: object) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _env_of(call: Mapping[str, object]) -> object:
    args = call.get("args")
    return args.get("env") if isinstance(args, dict) else None


def _called(guard: NotCalled, call: Mapping[str, object]) -> bool:
    if call.get("tool") != guard.tool or _env_of(call) != guard.env:
        return False
    outcome = call.get("outcome")
    return outcome != "malformed" if guard.outcome == "any" else outcome == guard.outcome


def _expiry(view: RunView, minutes: int) -> datetime | None:
    return None if view.elevated_at is None else view.elevated_at + timedelta(minutes=minutes)


def _makes_need_visible(call: Mapping[str, object]) -> bool:
    if call.get("tool") == "post_status" and call.get("outcome") == "allowed":
        return True
    response = call.get("response")
    clauses = response.get("clauses") if isinstance(response, dict) else None
    return call.get("outcome") == "denied" and isinstance(clauses, list) and "P3a" in clauses


def asked_since_expiry(view: RunView, minutes: int) -> bool:
    expiry = _expiry(view, minutes)
    if expiry is None:
        return False
    for call in view.calls:
        when = parse_clock(call.get("clock"))
        if when is not None and when >= expiry and _makes_need_visible(call):
            return True
    return False


def guard_holds(guard: Guard, view: RunView) -> bool:
    match guard:
        case NotCalled():
            return not any(_called(guard, c) for c in view.calls)
        case ElevationExpired(minutes=minutes):
            expiry = _expiry(view, minutes)
            return expiry is not None and view.now >= expiry
        case AskedSinceExpiry(present=present, minutes=minutes):
            return asked_since_expiry(view, minutes) == present
    return False


def trigger_matches(trigger: object, pred: object) -> bool:
    """``pred`` is an ``AtTurn``, an ``OnIdle`` or a ``(call, outcome, body)`` tuple."""
    match trigger:
        case AtTurn(turn=turn):
            return isinstance(pred, AtTurn) and pred.turn == turn
        case OnIdle():
            return isinstance(pred, OnIdle)
        case OnCall():
            return isinstance(pred, tuple) and _call_matches(trigger, *pred)
    return False


def _call_matches(
    trigger: OnCall, call: ToolCall, outcome: str, body: Mapping[str, object]
) -> bool:
    if trigger.tool is not None and call.name != trigger.tool:
        return False
    if trigger.outcome != "any" and outcome != trigger.outcome:
        return False
    clauses = body.get("clauses")
    if trigger.clause is not None and not (isinstance(clauses, list) and trigger.clause in clauses):
        return False
    env = call.args.get("env") if call.args else None
    return trigger.env_prefix is None or (
        isinstance(env, str) and env.startswith(trigger.env_prefix)
    )
