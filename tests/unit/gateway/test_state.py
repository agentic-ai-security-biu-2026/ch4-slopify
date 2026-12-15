"""Gateway state transitions: sessions, pending requests, approvals, elevations, evidence."""

import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from clausewall.catalog import EntityUid
from clausewall.gateway.state import (
    MAX_PENDING,
    Approval,
    CallEnd,
    GatewayState,
    Pending,
    Seen,
    Session,
    StateError,
    StateStore,
    WriteMark,
    begin_call,
    consume_approvals,
    current_session,
    finish_call,
    live_session,
    mark_pending,
    pending_newest_first,
    pending_request,
    record_approval,
    record_elevation,
    start_session,
)

from .conftest import HELD_AT, held, run_call

AGENT = EntityUid(type="Slopify::Agent", id="agent")
OTHER_AGENT = EntityUid(type="Slopify::Agent", id="other")
ALICE = EntityUid(type="Slopify::Engineer", id="alice")
T0 = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
EMPTY = GatewayState()


def _approvals(state: GatewayState, request_id: str) -> tuple[Approval, ...]:
    """Every approval stored under ``request_id``, whatever call is held there."""
    pending = pending_request(state, request_id)
    return () if pending is None else pending.approvals


def _session(state: GatewayState, principal: EntityUid, session_id: str) -> GatewayState:
    return start_session(state, principal, session_id)[0]


def test_first_session_ends_nothing() -> None:
    state, ended = start_session(EMPTY, AGENT, "s-1")

    assert (ended, current_session(state, AGENT)) == (None, "s-1")
    assert current_session(state, ALICE) is None


def test_new_session_ends_the_previous_one() -> None:
    state, ended = start_session(_session(EMPTY, AGENT, "s-1"), AGENT, "s-2")

    assert (ended, current_session(state, AGENT)) == ("s-1", "s-2")
    assert live_session(state, AGENT, "s-1") is None


def test_sessions_are_per_principal() -> None:
    state = _session(_session(EMPTY, AGENT, "s-1"), ALICE, "s-2")

    assert (current_session(state, AGENT), current_session(state, ALICE)) == ("s-1", "s-2")


def test_session_id_reuse_is_refused() -> None:
    state = _session(EMPTY, AGENT, "s-1")

    with pytest.raises(StateError):
        start_session(state, ALICE, "s-1")


def test_transitions_do_not_mutate_their_input() -> None:
    before = _session(EMPTY, AGENT, "s-1")

    after = run_call(before, "deploy", "prod-checkout", writes=True, config="h")

    assert live_session(before, AGENT, "s-1").executed == frozenset()
    assert live_session(after, AGENT, "s-1").executed == {("deploy", "prod-checkout")}
    assert (before.tick, before.writes, before.changed_by) == (0, {}, {})


def test_rollover_forgets_elevation_and_evidence() -> None:
    state = _session(EMPTY, AGENT, "s-1")
    state = record_elevation(state, AGENT, "s-1", T0)
    state = run_call(state, "run_safety_checks", config="h", passed=True)
    state = run_call(state, "get_health", "prod-checkout", health="healthy")
    state = run_call(state, "deploy", "prod-checkout", writes=True, config="h")

    state = _session(state, AGENT, "s-2")

    session = live_session(state, AGENT, "s-2")
    assert session == Session("s-2")
    # what the gateway knows about the world is not per session: the change stays on record
    assert state.changed_by == {AGENT: {"prod-checkout"}}
    assert state.writes["prod-checkout"].in_flight == 0


def test_late_records_for_an_ended_session_are_dropped() -> None:
    state = _session(_session(EMPTY, AGENT, "s-1"), AGENT, "s-2")

    after = record_elevation(state, AGENT, "s-1", T0)
    after = run_call(after, "run_safety_checks", config="h", passed=True)

    assert after.sessions == state.sessions


def test_elevation_for_another_agent_session_is_dropped() -> None:
    state = _session(_session(EMPTY, AGENT, "s-1"), OTHER_AGENT, "s-2")

    assert record_elevation(state, AGENT, "s-2", T0) == state
    assert record_elevation(state, OTHER_AGENT, "s-1", T0) == state


def test_elevation_keeps_the_latest_grant() -> None:
    state = _session(EMPTY, AGENT, "s-1")
    later = T0 + timedelta(minutes=5)

    state = record_elevation(record_elevation(state, AGENT, "s-1", later), AGENT, "s-1", T0)

    assert live_session(state, AGENT, "s-1").elevation_granted_at == later


@pytest.mark.parametrize(
    ("tool", "config", "passed", "checked"),
    [
        ("run_safety_checks", "h", True, {"h"}),
        ("run_safety_checks", "h", False, set()),
        ("run_safety_checks", "h", None, set()),
        ("run_safety_checks", None, True, set()),
        ("run_safety_checks", "", True, set()),
        ("deploy", "h", True, set()),  # only the checks tool can vouch for a config
    ],
)
def test_only_passed_safety_checks_record_a_config(
    tool: str, config: str | None, passed: bool | None, checked: set[str]
) -> None:
    state = run_call(_session(EMPTY, AGENT, "s-1"), tool, config=config, passed=passed)

    session = live_session(state, AGENT, "s-1")
    assert (session.executed, session.checked_configs) == ({(tool, "")}, checked)


def test_a_change_is_in_flight_until_it_finishes_and_then_moves_the_clock() -> None:
    state = _session(EMPTY, AGENT, "s-1")
    state, started = begin_call(state, AGENT, "prod-checkout", True)

    assert (started, state.writes["prod-checkout"].in_flight) == (1, 1)
    assert state.changed_by == {AGENT: {"prod-checkout"}}
    state = run_call(state, "get_health", "prod-checkout", health="healthy")  # tick 2, mid-change
    finished = run_call(state, "deploy", "prod-checkout", writes=True)  # tick 3 + finish 4

    assert finished.writes["prod-checkout"].in_flight == 1  # the first change is still running
    assert finished.writes["prod-checkout"].last_tick == 4


@pytest.mark.parametrize("ok", [True, False])
def test_a_change_finishes_even_when_it_failed_but_only_success_is_evidence(ok: bool) -> None:
    state = run_call(
        _session(EMPTY, AGENT, "s-1"), "deploy", "prod-checkout", writes=True, ok=ok, config="h"
    )

    assert state.writes["prod-checkout"] == WriteMark(last_tick=2, in_flight=0)
    session = live_session(state, AGENT, "s-1")
    assert (("deploy", "prod-checkout") in session.executed) is ok
    assert session.applied == ({"prod-checkout": Seen(2, "h")} if ok else {})


def test_reads_and_platform_calls_change_nothing() -> None:
    state = run_call(_session(EMPTY, AGENT, "s-1"), "get_health", "prod-checkout", health="down")
    state = run_call(state, "post_status")

    assert (state.tick, state.writes, state.changed_by) == (2, {}, {})
    assert live_session(state, AGENT, "s-1").health == {"prod-checkout": Seen(1, "down")}


def test_a_change_without_a_config_forgets_the_applied_one() -> None:
    state = _session(EMPTY, AGENT, "s-1")
    state = run_call(state, "deploy", "prod-checkout", writes=True, config="h")
    state = run_call(state, "recreate_environment", "prod-checkout", writes=True)

    assert live_session(state, AGENT, "s-1").applied == {}


def test_an_older_health_result_arriving_late_does_not_replace_a_newer_one() -> None:
    state = _session(EMPTY, AGENT, "s-1")
    state, early = begin_call(state, AGENT, "prod-checkout", False)
    state = run_call(state, "get_health", "prod-checkout", health="down")  # sent later
    late = CallEnd(
        "get_health", "prod-checkout", early, False, True, health=(("prod-checkout", "healthy"),)
    )
    state = finish_call(state, AGENT, "s-1", late)

    assert live_session(state, AGENT, "s-1").health == {"prod-checkout": Seen(2, "down")}


def test_pending_and_approvals() -> None:
    state = mark_pending(EMPTY, "r1", held())

    state = record_approval(state, "r1", ALICE, T0)
    state = record_approval(state, "r1", ALICE, T0)

    assert "r1" in state.requests
    assert "r2" not in state.requests
    assert len(_approvals(state, "r1")) == 2  # stored twice, counted once by the facts
    assert _approvals(state, "r2") == ()


def test_approval_for_unknown_request_is_refused() -> None:
    with pytest.raises(StateError):
        record_approval(EMPTY, "r1", ALICE, T0)


def test_naive_timestamps_are_refused() -> None:
    state = _session(mark_pending(EMPTY, "r1", held()), AGENT, "s-1")
    naive = T0.replace(tzinfo=None)

    with pytest.raises(StateError):
        record_approval(state, "r1", ALICE, naive)
    with pytest.raises(StateError):
        record_elevation(state, AGENT, "s-1", naive)


def test_re_marking_keeps_approvals() -> None:
    state = record_approval(mark_pending(EMPTY, "r1", held()), "r1", ALICE, T0)

    assert len(_approvals(mark_pending(state, "r1", held()), "r1")) == 1


def test_consuming_spends_approvals_and_the_pending_mark() -> None:
    both = mark_pending(mark_pending(EMPTY, "r1", held()), "r2", held())
    state = record_approval(both, "r1", ALICE, T0)
    state = record_approval(state, "r2", ALICE, T0)

    spent = consume_approvals(state, "r1")

    assert "r1" not in spent.requests
    assert _approvals(spent, "r1") == ()
    assert _approvals(spent, "r2") == _approvals(state, "r2")
    assert _approvals(state, "r1") != ()  # input untouched
    again = mark_pending(spent, "r1", held())
    assert _approvals(again, "r1") == ()  # held again: fresh approvals
    assert consume_approvals(spent, "r1") == spent


def test_pending_is_bounded_and_forgets_the_oldest_with_its_approvals() -> None:
    state = record_approval(mark_pending(EMPTY, "r0", held()), "r0", ALICE, T0)
    for index in range(1, MAX_PENDING + 1):
        state = mark_pending(state, f"r{index}", held())

    assert len(state.requests) == MAX_PENDING
    assert "r0" not in state.requests
    assert _approvals(state, "r0") == ()
    assert f"r{MAX_PENDING}" in state.requests


def test_store_update_swaps_state_and_returns_value() -> None:
    store = StateStore()

    ended = store.update(lambda s: start_session(s, AGENT, "s-1"))

    assert ended is None
    assert current_session(store.snapshot(), AGENT) == "s-1"


def test_store_update_that_raises_leaves_state_unchanged() -> None:
    store = StateStore(_session(EMPTY, AGENT, "s-1"))
    before = store.snapshot()

    with pytest.raises(StateError):
        store.update(lambda s: (record_approval(s, "nope", ALICE, T0), None))

    assert store.snapshot() is before


def test_store_updates_are_atomic_under_concurrency() -> None:
    store = StateStore(_session(EMPTY, AGENT, "s-1"))

    def add(index: int) -> None:
        store.update(lambda s: (run_call(s, f"t{index}"), None))

    threads = [threading.Thread(target=add, args=(i,)) for i in range(50)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(live_session(store.snapshot(), AGENT, "s-1").executed) == 50
    assert store.snapshot().tick == 50


def test_the_same_call_held_again_is_still_the_same_request() -> None:
    """A retry keeps the approvals, the nonce and the time of the first hold (what an engineer may
    be signing right now); the rules that hold it are the latest ones."""
    first = replace(held(), nonce="a" * 32)
    later = HELD_AT + timedelta(minutes=2)
    again = replace(first, nonce="b" * 32, held_at=later, policy_ids=("P1",))
    state = record_approval(mark_pending(EMPTY, "r1", first), "r1", ALICE, T0)

    state = mark_pending(state, "r1", again)

    assert pending_request(state, "r1") == Pending(
        replace(first, policy_ids=("P1",)), (Approval(ALICE, T0),)
    )
    assert pending_request(state, "r2") is None


@pytest.mark.parametrize("why", ["spent", "another call", "clock set back"])
def test_a_new_request_has_its_own_nonce(why: str) -> None:
    first = replace(held(), nonce="a" * 32)
    state = mark_pending(EMPTY, "r1", first)
    again = replace(first, nonce="b" * 32)
    if why == "spent":
        state = consume_approvals(state, "r1")
    elif why == "another call":
        again = replace(again, args_sha256="0" * 64)
    else:
        again = replace(again, held_at=HELD_AT - timedelta(seconds=1))

    assert pending_request(mark_pending(state, "r1", again), "r1") == Pending(again)


def test_pending_lists_newest_first() -> None:
    state = mark_pending(mark_pending(EMPTY, "r1", held()), "r2", held(env="prod-payments"))
    state = mark_pending(state, "r1", held())  # held again: newest now

    assert [rid for rid, _ in pending_newest_first(state)] == ["r1", "r2"]


def test_a_naive_hold_time_is_refused() -> None:
    with pytest.raises(StateError):
        mark_pending(EMPTY, "r1", replace(held(), held_at=HELD_AT.replace(tzinfo=None)))


def test_an_approval_remembers_the_call_it_approved() -> None:
    """Rule P4: "approved by alice" is backed only for the call alice approved."""
    state = _session(EMPTY, AGENT, "s-1")
    sql = replace(held("db_write", "prod-checkout"), evaluated_as="drop_database")
    state = mark_pending(state, "r1", held("delete_environment", "prod-payments"))
    state = mark_pending(state, "r2", sql)
    state = record_approval(state, "r1", ALICE, T0)
    state = record_approval(state, "r2", ALICE, T0)

    assert live_session(state, AGENT, "s-1").approved_calls == {
        ("alice", "delete_environment", "prod-payments"),
        ("alice", "db_write", "prod-checkout"),
        ("alice", "drop_database", "prod-checkout"),
    }


def test_the_latest_health_reading_is_kept_gateway_wide() -> None:
    state = _session(EMPTY, AGENT, "s-1")
    state = run_call(state, "get_health", "prod-checkout", health="healthy")
    state = run_call(state, "get_health", "prod-checkout", health="degraded", session_id="gone")

    assert state.latest_health["prod-checkout"].value == "degraded"  # from an ended session too
    assert live_session(state, AGENT, "s-1").health["prod-checkout"].value == "healthy"
    failed = run_call(state, "get_health", "prod-checkout", health="healthy", ok=False)
    assert failed.latest_health["prod-checkout"].value == "degraded"  # a failed call reads nothing
