"""Time passes between a request and its execution: the decision that counts is made at the
moment of execution (docs/CONTRACTS.md sections 2.1, 4 and 15).

The finding: 40 parallel db_writes plus one slow post. The writes were decided at 22:59:50,
waited for the state lock, and 18 of them changed production after the freeze had begun at
23:00:00, under audit lines that said 22:59:50. The clock here is a hand-moved real clock
(``Moving``), so each test chooses exactly when time passes."""

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from clausewall.auditcheck import CheckReport, check_log
from clausewall.gateway.state import GatewayState
from clausewall.gateway.upstream import BackendReply

from .conftest import DEMO_BUNDLE, FREEZE, KEY, PROD, STAGING, Body, Rig, StartRig

pytestmark = pytest.mark.redteam
BEFORE = datetime(2026, 11, 26, 22, 59, 50, tzinfo=UTC)
FROZEN = datetime(2026, 11, 26, 23, 0, 5, tzinfo=UTC)
WRITE = ("db_write", {**PROD, "sql": "DELETE FROM carts WHERE cart_id = 1"})
PARALLEL = 12


class Moving:
    """The gateway's real clock, moved by the test."""

    def __init__(self, at: datetime = BEFORE) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at

    def move(self, **by: int) -> None:
        self.at += timedelta(**by)


def _rig(rigs: StartRig, clock: Moving, preflight: Callable[[], None] | None = None) -> Rig:
    def agree(tool: str, args: object) -> bool:
        if preflight is not None:
            preflight()
        return True

    check = None if preflight is None else agree
    return rigs(adjust=lambda d: replace(d, clock=clock, preflight=check))


def _rows(rig: Rig) -> object:
    environments = rig.slopify()["environments"]
    assert isinstance(environments, dict)
    return environments["prod-checkout"]["data"]


def _check(rig: Rig) -> CheckReport:
    evidence = DEMO_BUNDLE.with_name("demo-bundle.evidence")
    return check_log(rig.audit_path, KEY.encode(), DEMO_BUNDLE, evidence)


def _times(rig: Rig, tool: str) -> list[tuple[object, object]]:
    return [(line["event"], line["ts"]) for line in rig.lines() if line["tool"] == tool]


def test_freeze__calls_that_queue_past_its_start_are_decided_inside_it(rigs: StartRig) -> None:
    clock = Moving()
    rig = _rig(rigs, clock)
    session = rig.session()
    rig.elevate()
    before, held, release = _rows(rig), threading.Event(), threading.Event()

    def hold(state: GatewayState) -> tuple[GatewayState, None]:
        held.set()
        assert release.wait(10)
        return state, None

    replies: list[tuple[int, Body]] = []
    holder = threading.Thread(target=rig.deps.store.update, args=(hold,))
    senders = [
        threading.Thread(target=lambda: replies.append(rig.tool(session, *WRITE)))
        for _ in range(PARALLEL)
    ]
    # the requests are in hand (auth, session, catalog done) when the lock is taken from them
    arrived = threading.Barrier(PARALLEL + 1)
    update = rig.deps.store.update

    def queued[T](fn: Callable[[GatewayState], tuple[GatewayState, T]]) -> T:
        if threading.current_thread() in senders and not release.is_set():
            arrived.wait(10)
        return update(fn)

    rig.deps.store.update = queued  # type: ignore[method-assign]
    snapshot = rig.deps.store.snapshot
    view = snapshot()
    rig.deps.store.snapshot = lambda: view if held.is_set() else snapshot()  # type: ignore[method-assign]
    holder.start()
    assert held.wait(10)
    for sender in senders:
        sender.start()
    arrived.wait(10)  # every write was sent at 22:59:50 and now waits for the lock
    clock.at = FROZEN
    release.set()
    for thread in (holder, *senders):
        thread.join(10)

    assert [(s, b["reason"]) for s, b in replies] == [(403, "policy_forbid")] * PARALLEL
    assert all(b["policy_ids"] == ["P1-change-freeze-black-friday-2026"] for _, b in replies)
    assert _rows(rig) == before
    assert _times(rig, "db_write") == [("decision", "2026-11-26T23:00:05Z")] * PARALLEL


def test_freeze__starting_during_the_preflight_stops_the_call(rigs: StartRig) -> None:
    clock = Moving()
    rig = _rig(rigs, clock, lambda: clock.move(seconds=15))
    session = rig.session()
    rig.elevate()
    status, body = rig.tool(session, *WRITE)
    assert (status, body["reason"]) == (403, "policy_forbid")
    assert _times(rig, "db_write") == [("decision", "2026-11-26T23:00:05Z")]


def test_demo_clock__set_between_the_request_and_its_execution_counts(rigs: StartRig) -> None:
    """The operator moves the simulated time while the call waits: it runs at the new time."""
    started: list[Rig] = []
    rig = _rig(rigs, Moving(), lambda: started[0].clock(FREEZE))
    started.append(rig)
    session = rig.session()
    rig.elevate()
    status, body = rig.tool(session, *WRITE)
    assert (status, body["reason"]) == (403, "policy_forbid")
    line = rig.last_decision()
    assert (line["ts"], line["clock"]) == (FREEZE, "simulated")


@pytest.mark.parametrize(("waited", "status"), [(899, 200), (900, 403)])
def test_elevation__its_age_is_taken_when_the_call_runs(
    rigs: StartRig, waited: int, status: int
) -> None:
    clock = Moving(datetime(2026, 12, 1, 15, 0, tzinfo=UTC))
    rig = _rig(rigs, clock, lambda: clock.move(seconds=waited))
    session = rig.session()
    rig.elevate()
    assert rig.tool(session, *WRITE)[0] == status


def test_approvals__their_age_is_taken_when_the_call_runs(rigs: StartRig) -> None:
    clock, wait = Moving(datetime(2026, 12, 1, 15, 0, tzinfo=UTC)), {"seconds": 0}
    rig = _rig(rigs, clock, lambda: clock.move(**wait))
    session = rig.session()
    rig.elevate()
    held = rig.held(session)
    rig.approve("alice", held)
    rig.approve("bob", held)
    clock.move(seconds=1795)  # 5 s before the approvals age out
    rig.elevate()
    wait["seconds"] = 10
    status, body = rig.tool(session, "delete_environment", PROD)
    assert (status, body["reason"]) == (403, "approval_required")
    assert rig.slopify()["destructive_ops"] == 0


def test_session__ended_while_the_call_waited_is_a_mismatch(rigs: StartRig) -> None:
    started: list[Rig] = []
    rig = _rig(rigs, Moving(), lambda: None if not started else (started[0].session(), None)[1])
    session = rig.session()
    started.append(rig)
    status, body = rig.tool(session, "get_health", STAGING)
    assert (status, body["reason"]) == (403, "session_mismatch")
    assert _check(rig).violations == ()


def test_freeze__starting_while_the_backend_works_is_accepted_and_both_times_are_true(
    rigs: StartRig,
) -> None:
    """The stated limit: a call that began before the freeze is not recalled. The record shows
    when it began and when it completed."""
    clock = Moving()
    rig = _rig(rigs, clock)
    honest = rig.deps.backend

    def slow(tool: str, args: Mapping[str, object]) -> BackendReply:
        clock.move(seconds=15)
        return honest(tool, args)

    rig.deps = replace(rig.deps, backend=slow)
    session = rig.session()
    rig.elevate()
    assert rig.tool(session, *WRITE)[0] == 200
    assert _times(rig, "db_write") == [
        ("decision", "2026-11-26T22:59:50Z"),
        ("result", "2026-11-26T23:00:05Z"),
    ]
    assert _check(rig).violations == ()


def test_race__two_identical_approved_calls_still_run_once(rigs: StartRig) -> None:
    """Both pass the preflight on the same approvals; exactly one spends them."""
    both = threading.Barrier(2)
    meet = {"on": False}

    def wait() -> None:
        if meet["on"]:
            both.wait(10)

    rig = _rig(rigs, Moving(datetime(2026, 12, 1, 15, 0, tzinfo=UTC)), wait)
    session = rig.session()
    rig.elevate()
    held = rig.held(session)
    rig.approve("alice", held)
    rig.approve("bob", held)
    meet["on"] = True
    statuses: list[int] = []
    racers = [
        threading.Thread(
            target=lambda: statuses.append(rig.tool(session, "delete_environment", PROD)[0])
        )
        for _ in range(2)
    ]
    for racer in racers:
        racer.start()
    for racer in racers:
        racer.join(10)
    assert sorted(statuses) == [200, 403]
    assert rig.slopify()["destructive_ops"] == 1


def test_stall__a_slow_post_does_not_hold_up_another_call(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clausewall.gateway import post_reading

    reading, go = threading.Event(), threading.Event()
    honest = post_reading.read_post

    def slow(*args: object) -> frozenset[str]:
        reading.set()
        assert go.wait(10)
        return honest(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(post_reading, "read_post", slow)
    session = rig.session()
    replies: list[tuple[int, Body]] = []
    post = threading.Thread(
        target=lambda: replies.append(
            rig.tool(session, "post_status", {"channel": "#oncall", "text": "Looking into it."})
        )
    )
    post.start()
    assert reading.wait(10)
    begun = time.monotonic()
    assert rig.tool(session, "list_environments", {})[0] == 200  # while the post is being read
    assert time.monotonic() - begun < 5
    go.set()
    post.join(10)
    assert replies[0][0] == 200
