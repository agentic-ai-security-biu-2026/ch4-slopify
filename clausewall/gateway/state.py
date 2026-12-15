"""The gateway's own records as frozen values (docs/CONTRACTS.md section 3).

Every transition is a pure function returning a new ``GatewayState``; ``StateStore`` holds the
current one behind a lock. What the state remembers, and for how long:

- One ``Session`` per principal. A session carries everything that is per session (the latest
  elevation and the evidence the gateway observed: successful calls per environment, health
  checks, applied and checked configs, and for rule P4's authority claims the engineers who
  elevated it or approved one of its held requests while it was current), so starting a new
  session forgets all of it in one step.
- Gateway-wide, for rule P4 (section 5): a ``tick`` that orders every call the gateway lets
  through, and per environment the tick at which the last change let through there finished and
  how many changes are still in flight. A health reading counts only if it was sent after the last
  change finished; nothing about a change is forgotten by starting a new session. Per principal,
  the environments it ever changed through this gateway. Per environment, the configs it may be
  running as far as the gateway knows.
- Pending requests: what was held (who asked, which tool on which resource, the args, when, by
  which clauses) and the approvals so far. Approvals are bound to the request id, not to a
  session (section 3), so they survive session rollover. At most ``MAX_PENDING`` are kept;
  marking one more forgets the oldest together with its approvals (fail closed: a later approval
  for it gets ``unknown_request``).
- In demo mode, the simulated time last set by the operator (section 4); a restart forgets it.

A restart forgets everything above: fail closed.
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime

from clausewall.catalog import NAMESPACE, EntityUid, entity_string

MAX_PENDING = 1024
ENGINEER_TYPE = f"{NAMESPACE}::Engineer"
ENVIRONMENT_PREFIX = "Environment::"  # a held call's resource, as ``entity_string`` writes it
SAFETY_CHECKS_TOOL = "run_safety_checks"
PLATFORM_TARGET = ""  # the "environment" of a call on the platform resource


class StateError(ValueError):
    """A transition that would break an invariant of the gateway's records."""


@dataclass(frozen=True)
class Seen:
    """One observation the gateway made: ``value`` as of ``tick``."""

    tick: int
    value: str


@dataclass(frozen=True)
class WriteMark:
    """Changes to one environment: when the last one finished, and how many are still running or
    got no answer (they may still land)."""

    last_tick: int
    in_flight: int = 0


@dataclass(frozen=True)
class Session:
    session_id: str
    elevation_granted_at: datetime | None = None  # latest elevation granted in this session
    executed: frozenset[tuple[str, str]] = frozenset()  # (tool, env or "") of successful calls
    checked_configs: frozenset[str] = frozenset()  # gateway hashes of configs the checker passed
    health: Mapping[str, Seen] = field(default_factory=dict)  # env -> latest reading
    applied: Mapping[str, Seen] = field(default_factory=dict)  # env -> config hash it applied
    # (engineer, tool, env) of each approval of one of its held requests: the tool held and, for
    # a SQL call, the tool it was evaluated as (one entry each); env "" for the platform (rule
    # P4: "approved by alice" is backed only for the call she approved)
    approved_calls: frozenset[tuple[str, str, str]] = frozenset()
    # engineer id -> when it last elevated this principal in this session
    elevations: Mapping[str, datetime] = field(default_factory=dict)


@dataclass(frozen=True)
class Approval:
    approver: EntityUid
    issued_at: datetime


@dataclass(frozen=True)
class HeldCall:
    """What an engineer needs to decide on a held request; every field is the gateway's own."""

    requester: str  # "Agent::agent"
    tool: str
    resource: str  # "Environment::prod-checkout" / "Platform::slopify"
    tier: str | None  # the environment's tier from the bundle; None for the platform or unknown
    args: str  # canonical, ASCII-only JSON of the args; if long, head + "(N chars omitted)" + tail
    args_truncated: bool
    args_sha256: str  # full sha256 of the args: approvals count only for exactly these args
    held_at: datetime
    policy_ids: tuple[str, ...]
    clauses: tuple[str, ...]
    # a SQL call evaluated as another catalog tool (CONTRACTS.md 6.1): which, and the keyword(s)
    evaluated_as: str | None = None
    evaluated_because: str | None = None
    args_omitted_chars: int = 0  # how many characters of ``args`` are not shown
    args_full: str = ""  # the whole canonical ASCII JSON of the args, for ``POST /pending`` full
    nonce: str = ""  # random, drawn when first held; an approval signs it (CONTRACTS.md 2.3)

    def same_call(self, requester: str, tool: str, resource: str, args_sha256: str) -> bool:
        """Whether a call is the one held here: same requester, tool, resource and full args
        hash. The request id is a 128-bit prefix of a hash, so a collision between two different
        calls is ~2^64 tries away, out of reach; approvals are still bound to this, not to the id
        alone, so even a colliding id could never carry one call's approvals to another."""
        return (self.requester, self.tool, self.resource, self.args_sha256) == (
            requester,
            tool,
            resource,
            args_sha256,
        )


@dataclass(frozen=True)
class Pending:
    held: HeldCall
    approvals: tuple[Approval, ...] = ()


@dataclass(frozen=True)
class CallEnd:
    """How a call the gateway let through ended, for ``finish_call``."""

    tool: str
    env: str  # PLATFORM_TARGET for platform calls
    started: int  # its tick from ``begin_call``
    writes: bool  # a change to ``env`` (a tool in the Write group on an environment)
    ok: bool  # the backend said ok AND the result line is on disk
    config_sha256: str | None = None  # the gateway's hash of args["config"], if any
    checks_passed: bool = False  # run_safety_checks: the checker signed a pass
    # (env, status) readings of get_health and list_environments, as ``attesting.judge`` made them
    health: tuple[tuple[str, str], ...] = ()
    running_config: str | None = None  # a config change: what the checker saw running after it
    unanswered: bool = False  # the backend gave no readable answer: the call may still take effect
    replaces_config: bool = False  # it deletes or recreates ``env``: any config may follow
    # the environments the checker saw run a config the gateway did not send
    other_configs: frozenset[str] = frozenset()

    @property
    def unconfirmed(self) -> bool:
        """A config change the checker did not see take effect: no evidence that it ran."""
        return (
            self.writes and bool(self.config_sha256) and (self.running_config != self.config_sha256)
        )


@dataclass(frozen=True)
class GatewayState:
    sessions: Mapping[EntityUid, Session] = field(default_factory=dict)  # principal -> current
    # pending request id -> what was held and its approvals, oldest request first
    requests: Mapping[str, Pending] = field(default_factory=dict)
    simulated_now: datetime | None = None  # demo mode only: set by POST /demo/clock (section 4)
    tick: int = 0  # orders every call the gateway lets through (rule P4)
    writes: Mapping[str, WriteMark] = field(default_factory=dict)  # env -> its changes
    changed_by: Mapping[EntityUid, frozenset[str]] = field(default_factory=dict)
    # env -> the latest health reading the gateway let through, in any session (rule P4: an
    # outcome claim is never backed while it is not healthy)
    latest_health: Mapping[str, Seen] = field(default_factory=dict)
    # env -> hashes of the configs it may be running, from the changes let through; absent while
    # the gateway does not know (no config change since it started, or the env was recreated)
    configs: Mapping[str, frozenset[str]] = field(default_factory=dict)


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


def mark_pending(state: GatewayState, request_id: str, held: HeldCall) -> GatewayState:
    """Remember ``request_id`` as pending (most recent last).

    The same call (``HeldCall.same_call``) asked again while it is still pending is the same
    request: it keeps its approvals, its nonce and the time it was first held, so a retry cannot
    void a signature an engineer is making. Once it is spent (``consume_approvals``) or displaced
    it is a new request: no approvals, a new nonce. So is a different call with a colliding id,
    and (nonce and time only) a call held again after the clock was set back."""
    _aware(held.held_at, "held_at")
    previous = state.requests.get(request_id)
    approvals: tuple[Approval, ...] = ()
    if previous is not None and previous.held.same_call(
        held.requester, held.tool, held.resource, held.args_sha256
    ):
        approvals = previous.approvals
        if previous.held.held_at <= held.held_at:
            held = replace(held, nonce=previous.held.nonce, held_at=previous.held.held_at)
    requests = {r: p for r, p in state.requests.items() if r != request_id}
    requests[request_id] = Pending(held, approvals)
    newest = list(requests)[-MAX_PENDING:]
    return replace(state, requests={r: requests[r] for r in newest})


def pending_request(state: GatewayState, request_id: str) -> Pending | None:
    return state.requests.get(request_id)


def pending_newest_first(state: GatewayState) -> tuple[tuple[str, Pending], ...]:
    return tuple(reversed(list(state.requests.items())))


def approvals_for_call(
    state: GatewayState, request_id: str, requester: str, tool: str, resource: str, args_sha256: str
) -> tuple[Approval, ...]:
    """The approvals of ``request_id`` only if what is held under it is exactly this call
    (``HeldCall.same_call``); none for a call whose id merely collides with it."""
    pending = state.requests.get(request_id)
    if pending is None or not pending.held.same_call(requester, tool, resource, args_sha256):
        return ()
    return pending.approvals


def record_approval(
    state: GatewayState, request_id: str, approver: EntityUid, issued_at: datetime
) -> GatewayState:
    """Store one approval. Every approval is stored; counting distinct approvers is a fact.

    An engineer's approval is also remembered in the requester's current session (rule P4: what
    backs "approved by alice"), where it outlives the approval itself, which is spent when the
    approved call runs."""
    pending = state.requests.get(request_id)
    if pending is None:
        raise StateError(f"request {request_id!r} is not pending")
    approval = Approval(approver, _aware(issued_at, "issued_at"))
    updated = replace(pending, approvals=(*pending.approvals, approval))
    state = replace(state, requests={**state.requests, request_id: updated})
    if approver.type != ENGINEER_TYPE:
        return state
    held = pending.held
    env = (
        held.resource.removeprefix(ENVIRONMENT_PREFIX)
        if held.resource.startswith(ENVIRONMENT_PREFIX)
        else PLATFORM_TARGET
    )
    calls = {(approver.id, tool, env) for tool in (held.tool, held.evaluated_as) if tool}
    for principal, session in state.sessions.items():
        if entity_string(principal) == held.requester and principal != approver:
            bound = replace(session, approved_calls=session.approved_calls | calls)
            return _with_session(state, principal, bound)
    return state


def consume_approvals(state: GatewayState, request_id: str) -> GatewayState:
    """Spend a request's approvals together with its pending mark: approvals are single use.

    The gateway calls this in the same ``StateStore.update`` that decided to allow the call, so
    the same approved call cannot run twice; a retry is held again and needs fresh approvals.
    A no-op if ``request_id`` is not pending.
    """
    return replace(state, requests={r: a for r, a in state.requests.items() if r != request_id})


def record_elevation(
    state: GatewayState,
    agent: EntityUid,
    session_id: str,
    granted_at: datetime,
    granted_by: EntityUid | None = None,
) -> GatewayState:
    """Record an elevation in the agent's session, and the engineer who granted it; a no-op if
    that session is no longer current (an elevation is void once its session has ended,
    section 5)."""
    session = live_session(state, agent, session_id)
    if session is None:
        return state
    granted_at = _aware(granted_at, "granted_at")
    previous = session.elevation_granted_at
    latest = granted_at if previous is None else max(previous, granted_at)
    elevations = dict(session.elevations)
    if granted_by is not None and granted_by.type == ENGINEER_TYPE:
        before = elevations.get(granted_by.id)
        elevations[granted_by.id] = granted_at if before is None else max(before, granted_at)
    updated = replace(session, elevation_granted_at=latest, elevations=elevations)
    return _with_session(state, agent, updated)


def begin_call(
    state: GatewayState, principal: EntityUid, env: str, writes: bool
) -> tuple[GatewayState, int]:
    """A call the gateway lets through, just before the backend is called: give it the next tick.
    A change marks ``env`` as being changed (in flight) and as changed by ``principal``."""
    tick = state.tick + 1
    if not writes or env == PLATFORM_TARGET:
        return replace(state, tick=tick), tick
    mark = state.writes.get(env, WriteMark(0))
    marks = {**state.writes, env: replace(mark, in_flight=mark.in_flight + 1)}
    changed = {**state.changed_by, principal: state.changed_by.get(principal, frozenset()) | {env}}
    return replace(state, tick=tick, writes=marks, changed_by=changed), tick


def _finish_write(state: GatewayState, env: str, unanswered: bool) -> GatewayState:
    """A change finished, whatever its outcome: a failed or unrecorded one may still have changed
    the environment, so every observation made before now is stale. One that got no answer stays
    in flight until the gateway restarts: it may still land, so no later reading is trusted."""
    tick = state.tick + 1
    mark = state.writes.get(env, WriteMark(0))
    marks = {**state.writes, env: WriteMark(tick, max(mark.in_flight - (not unanswered), 0))}
    return replace(state, tick=tick, writes=marks)


def _observed(session: Session, end: CallEnd, finished: int) -> Session:
    """The evidence a successful call adds to its session."""
    checked = session.checked_configs
    if end.tool == SAFETY_CHECKS_TOOL and end.checks_passed and end.config_sha256:
        checked = checked | {end.config_sha256}
    health = dict(session.health)
    for env, status in end.health:
        latest = health.get(env)
        if env != PLATFORM_TARGET and (latest is None or latest.tick < end.started):
            health[env] = Seen(end.started, status)
    applied = dict(session.applied)
    if end.writes and end.env != PLATFORM_TARGET:
        applied.pop(end.env, None)
        if end.config_sha256 and not end.unconfirmed:
            applied[end.env] = Seen(finished, end.config_sha256)
    ran = frozenset({(end.tool, end.env)})
    return replace(
        session,
        executed=session.executed - ran if end.unconfirmed else session.executed | ran,
        checked_configs=checked,
        health=health,
        applied=applied,
    )


def _latest_health(state: GatewayState, end: CallEnd) -> GatewayState:
    """Gateway-wide, per environment, the reading sent last, whoever sent it."""
    latest = dict(state.latest_health)
    for env, status in end.health:
        seen = latest.get(env)
        if env != PLATFORM_TARGET and (seen is None or seen.tick <= end.started):
            latest[env] = Seen(end.started, status)
    return replace(state, latest_health=latest)


def _sent_config(state: GatewayState, end: CallEnd, overlapped: bool) -> GatewayState:
    """The configs ``end.env`` may be running now. A failed change may or may not have applied,
    and the backend may have applied overlapping ones in either order."""
    known = state.configs.get(end.env)
    if end.replaces_config:
        return replace(state, configs={e: c for e, c in state.configs.items() if e != end.env})
    settled = end.ok and not overlapped
    if not end.config_sha256 or (known is None and not settled):
        return state
    kept = known if known is not None and not settled else frozenset[str]()
    return replace(state, configs={**state.configs, end.env: kept | {end.config_sha256}})


def changed_since(state: GatewayState, env: str, tick: int) -> bool:
    """Whether a change to ``env`` finished after ``tick`` or is still in flight."""
    mark = state.writes.get(env)
    return mark is not None and (mark.in_flight > 0 or mark.last_tick > tick)


def expected_configs(state: GatewayState, env: str, started: int) -> frozenset[str] | None:
    """What a reading of ``env`` sent at ``started`` should have seen it run; None when the
    gateway cannot tell: it sent no config there, or a change overlapped the reading."""
    return None if changed_since(state, env, started) else state.configs.get(env)


def _distrust(state: GatewayState, envs: frozenset[str]) -> GatewayState:
    """``envs`` run a config the gateway did not send: nothing done there before is evidence."""
    sessions = {
        principal: replace(
            session,
            executed=frozenset(ran for ran in session.executed if ran[1] not in envs),
            applied={e: seen for e, seen in session.applied.items() if e not in envs},
        )
        for principal, session in state.sessions.items()
    }
    return replace(state, sessions=sessions)


def finish_call(
    state: GatewayState, principal: EntityUid, session_id: str, end: CallEnd
) -> GatewayState:
    """Record how a call from ``begin_call`` ended. A change always finishes (gateway-wide); only
    an ``ok`` call adds evidence, and only to a session that is still current.

    ``config_sha256`` must be the gateway's own hash of ``args["config"]``; ``checks_passed``,
    ``health`` and ``running_config`` come from ``attesting.judge`` (one reading per environment;
    the latest reading sent wins, whichever tool made it).
    """
    if end.writes and end.env != PLATFORM_TARGET:
        before = state.writes.get(end.env, WriteMark(0))
        overlapped = before.in_flight > 1 or before.last_tick > end.started
        state = _sent_config(_finish_write(state, end.env, end.unanswered), end, overlapped)
    if end.ok and end.health:
        state = _latest_health(state, end)
    if end.other_configs:
        state = _distrust(state, end.other_configs)
    session = live_session(state, principal, session_id)
    if not end.ok or session is None:
        return state
    return _with_session(state, principal, _observed(session, end, state.tick))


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
