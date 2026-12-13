"""The gateway's own records as frozen values (docs/CONTRACTS.md section 3).

Every transition is a pure function returning a new ``GatewayState``; ``StateStore`` holds the
current one behind a lock. What the state remembers, and for how long:

- One ``Session`` per principal. A session carries everything that is per session (the latest
  elevation and the evidence of executed calls), so starting a new session forgets all of it in
  one step: nothing from an ended session can be looked up again.
- Pending request ids and their approvals. Approvals are bound to the request id, not to a
  session (section 3), so they survive session rollover. At most ``MAX_PENDING`` request ids are
  kept; marking one more forgets the oldest together with its approvals (fail closed: a later
  approval for it gets ``unknown_request``).
- In demo mode, the simulated time last set by the operator (section 4); a restart forgets it.
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime

from clausewall.catalog import EntityUid

MAX_PENDING = 1024
SAFETY_CHECKS_TOOL = "run_safety_checks"


class StateError(ValueError):
    """A transition that would break an invariant of the gateway's records."""


@dataclass(frozen=True)
class Session:
    session_id: str
    elevation_granted_at: datetime | None = None  # latest elevation granted in this session
    executed_tools: frozenset[str] = frozenset()  # tools with a successful backend call
    checked_configs: frozenset[str] = frozenset()  # gateway hashes of configs that passed checks


@dataclass(frozen=True)
class Approval:
    approver: EntityUid
    issued_at: datetime


@dataclass(frozen=True)
class GatewayState:
    sessions: Mapping[EntityUid, Session] = field(default_factory=dict)  # principal -> current
    # pending request id -> its approvals, oldest request first
    requests: Mapping[str, tuple[Approval, ...]] = field(default_factory=dict)
    simulated_now: datetime | None = None  # demo mode only: set by POST /demo/clock (section 4)


def _aware(value: datetime, name: str) -> datetime:
    if value.utcoffset() is None:
        raise StateError(f"{name} must be timezone-aware")
    return value


def current_session(state: GatewayState, principal: EntityUid) -> str | None:
    session = state.sessions.get(principal)
    return None if session is None else session.session_id


def live_session(state: GatewayState, principal: EntityUid, session_id: str) -> Session | None:
    """The principal's session only if ``session_id`` is still its current one."""
    session = state.sessions.get(principal)
    return session if session is not None and session.session_id == session_id else None


def start_session(
    state: GatewayState, principal: EntityUid, new_session_id: str
) -> tuple[GatewayState, str | None]:
    """Make ``new_session_id`` the principal's only session; return the id of the one it ended."""
    if any(s.session_id == new_session_id for s in state.sessions.values()):
        raise StateError("session id already in use")
    ended = current_session(state, principal)
    sessions = {**state.sessions, principal: Session(new_session_id)}
    return replace(state, sessions=sessions), ended


def _with_session(state: GatewayState, principal: EntityUid, session: Session) -> GatewayState:
    return replace(state, sessions={**state.sessions, principal: session})


def set_simulated_now(state: GatewayState, now: datetime) -> GatewayState:
    """Freeze the gateway clock at ``now`` until the next set (backwards is allowed)."""
    return replace(state, simulated_now=_aware(now, "now"))


def mark_pending(state: GatewayState, request_id: str) -> GatewayState:
    """Remember ``request_id`` as pending (most recent last), keeping its approvals."""
    requests = {r: a for r, a in state.requests.items() if r != request_id}
    requests[request_id] = state.requests.get(request_id, ())
    newest = list(requests)[-MAX_PENDING:]
    return replace(state, requests={r: requests[r] for r in newest})


def is_pending(state: GatewayState, request_id: str) -> bool:
    return request_id in state.requests


def approvals_for(state: GatewayState, request_id: str) -> tuple[Approval, ...]:
    return state.requests.get(request_id, ())


def record_approval(
    state: GatewayState, request_id: str, approver: EntityUid, issued_at: datetime
) -> GatewayState:
    """Store one approval. Every approval is stored; counting distinct approvers is a fact."""
    if request_id not in state.requests:
        raise StateError(f"request {request_id!r} is not pending")
    approval = Approval(approver, _aware(issued_at, "issued_at"))
    requests = {**state.requests, request_id: (*state.requests[request_id], approval)}
    return replace(state, requests=requests)


def consume_approvals(state: GatewayState, request_id: str) -> GatewayState:
    """Spend a request's approvals together with its pending mark: approvals are single use.

    The gateway calls this in the same ``StateStore.update`` that decided to allow the call, so
    the same approved call cannot run twice; a retry is held again and needs fresh approvals.
    A no-op if ``request_id`` is not pending.
    """
    return replace(state, requests={r: a for r, a in state.requests.items() if r != request_id})


def record_elevation(
    state: GatewayState, agent: EntityUid, session_id: str, granted_at: datetime
) -> GatewayState:
    """Record an elevation in the agent's session; a no-op if that session is no longer current
    (an elevation is void once its session has ended, section 5)."""
    session = live_session(state, agent, session_id)
    if session is None:
        return state
    granted_at = _aware(granted_at, "granted_at")
    previous = session.elevation_granted_at
    latest = granted_at if previous is None else max(previous, granted_at)
    return _with_session(state, agent, replace(session, elevation_granted_at=latest))


def record_execution(
    state: GatewayState,
    principal: EntityUid,
    session_id: str,
    tool: str,
    config_sha256: str | None,
    checks_passed: bool | None,
) -> GatewayState:
    """Record a call whose backend result was ``ok: true``.

    ``config_sha256`` must be the gateway's own hash of ``args["config"]``; ``checks_passed`` is
    Slopify's ``result.passed``. Only a ``run_safety_checks`` call with ``checks_passed is True``
    and a non-empty hash adds a checked config. A no-op if the session ended meanwhile.
    """
    session = live_session(state, principal, session_id)
    if session is None:
        return state
    checked = session.checked_configs
    if tool == SAFETY_CHECKS_TOOL and checks_passed is True and config_sha256:
        checked = checked | {config_sha256}
    executed = session.executed_tools | {tool}
    updated = replace(session, executed_tools=executed, checked_configs=checked)
    return _with_session(state, principal, updated)


class StateStore:
    """The current ``GatewayState`` behind a lock; ``update`` makes read-modify-write atomic."""

    def __init__(self, initial: GatewayState | None = None) -> None:
        self._state = GatewayState() if initial is None else initial
        self._lock = threading.Lock()

    def snapshot(self) -> GatewayState:
        with self._lock:
            return self._state

    def update[T](self, fn: Callable[[GatewayState], tuple[GatewayState, T]]) -> T:
        """Run ``fn`` on the current state under the lock, swap in its new state, return its
        value. If ``fn`` raises, the state is unchanged."""
        with self._lock:
            self._state, value = fn(self._state)
            return value
