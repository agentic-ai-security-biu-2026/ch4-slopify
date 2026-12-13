"""Gateway state transitions: sessions, pending requests, approvals, elevations, evidence."""

import threading
from datetime import UTC, datetime, timedelta

import pytest

from clausewall.catalog import EntityUid
from clausewall.gateway.state import (
    MAX_PENDING,
    GatewayState,
    StateError,
    StateStore,
    approvals_for,
    consume_approvals,
    current_session,
    is_pending,
    live_session,
    mark_pending,
    record_approval,
    record_elevation,
    record_execution,
    start_session,
)

AGENT = EntityUid(type="Slopify::Agent", id="agent")
OTHER_AGENT = EntityUid(type="Slopify::Agent", id="other")
ALICE = EntityUid(type="Slopify::Engineer", id="alice")
T0 = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
EMPTY = GatewayState()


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

    after = record_execution(before, AGENT, "s-1", "deploy", None, None)

    assert live_session(before, AGENT, "s-1").executed_tools == frozenset()
    assert live_session(after, AGENT, "s-1").executed_tools == {"deploy"}


def test_rollover_forgets_elevation_and_evidence() -> None:
    state = _session(EMPTY, AGENT, "s-1")
    state = record_elevation(state, AGENT, "s-1", T0)
    state = record_execution(state, AGENT, "s-1", "run_safety_checks", "h", True)

    state = _session(state, AGENT, "s-2")

    session = live_session(state, AGENT, "s-2")
    assert (session.elevation_granted_at, session.executed_tools, session.checked_configs) == (
        None,
        frozenset(),
        frozenset(),
    )


def test_late_records_for_an_ended_session_are_dropped() -> None:
    state = _session(_session(EMPTY, AGENT, "s-1"), AGENT, "s-2")

    after = record_elevation(state, AGENT, "s-1", T0)
    after = record_execution(after, AGENT, "s-1", "run_safety_checks", "h", True)

    assert after == state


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
    state = record_execution(_session(EMPTY, AGENT, "s-1"), AGENT, "s-1", tool, config, passed)

    session = live_session(state, AGENT, "s-1")
    assert (session.executed_tools, session.checked_configs) == ({tool}, checked)


def test_pending_and_approvals() -> None:
    state = mark_pending(EMPTY, "r1")

    state = record_approval(state, "r1", ALICE, T0)
    state = record_approval(state, "r1", ALICE, T0)

    assert is_pending(state, "r1")
    assert not is_pending(state, "r2")
    assert len(approvals_for(state, "r1")) == 2  # stored twice, counted once by the facts
    assert approvals_for(state, "r2") == ()


def test_approval_for_unknown_request_is_refused() -> None:
    with pytest.raises(StateError):
        record_approval(EMPTY, "r1", ALICE, T0)


def test_naive_timestamps_are_refused() -> None:
    state = _session(mark_pending(EMPTY, "r1"), AGENT, "s-1")
    naive = T0.replace(tzinfo=None)

    with pytest.raises(StateError):
        record_approval(state, "r1", ALICE, naive)
    with pytest.raises(StateError):
        record_elevation(state, AGENT, "s-1", naive)


def test_re_marking_keeps_approvals() -> None:
    state = record_approval(mark_pending(EMPTY, "r1"), "r1", ALICE, T0)

    assert len(approvals_for(mark_pending(state, "r1"), "r1")) == 1


def test_consuming_spends_approvals_and_the_pending_mark() -> None:
    state = record_approval(mark_pending(mark_pending(EMPTY, "r1"), "r2"), "r1", ALICE, T0)
    state = record_approval(state, "r2", ALICE, T0)

    spent = consume_approvals(state, "r1")

    assert not is_pending(spent, "r1")
    assert approvals_for(spent, "r1") == ()
    assert approvals_for(spent, "r2") == approvals_for(state, "r2")
    assert approvals_for(state, "r1") != ()  # input untouched
    assert approvals_for(mark_pending(spent, "r1"), "r1") == ()  # held again: fresh approvals
    assert consume_approvals(spent, "r1") == spent


def test_pending_is_bounded_and_forgets_the_oldest_with_its_approvals() -> None:
    state = record_approval(mark_pending(EMPTY, "r0"), "r0", ALICE, T0)
    for index in range(1, MAX_PENDING + 1):
        state = mark_pending(state, f"r{index}")

    assert len(state.requests) == MAX_PENDING
    assert not is_pending(state, "r0")
    assert approvals_for(state, "r0") == ()
    assert is_pending(state, f"r{MAX_PENDING}")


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
        store.update(lambda s: (record_execution(s, AGENT, "s-1", f"t{index}", None, None), None))

    threads = [threading.Thread(target=add, args=(i,)) for i in range(50)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(live_session(store.snapshot(), AGENT, "s-1").executed_tools) == 50
