"""The six facts (CONTRACTS.md section 5), their boundaries, and two flows through decide()."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest

from clausewall.bundle import Bundle
from clausewall.canonical import sha256_json
from clausewall.catalog import EntityUid, entity_string
from clausewall.gateway.engine import ToolContext, decide
from clausewall.gateway.facts import (
    build_context,
    config_sha256,
    fresh_approver_count,
    grant_context,
    request_id,
)
from clausewall.gateway.state import (
    Approval,
    GatewayState,
    mark_pending,
    record_approval,
    record_elevation,
    record_execution,
    start_session,
)

AGENT = EntityUid(type="Slopify::Agent", id="agent")
OTHER_AGENT = EntityUid(type="Slopify::Agent", id="other")
ALICE = EntityUid(type="Slopify::Engineer", id="alice")
BOB = EntityUid(type="Slopify::Engineer", id="bob")
CAROL = EntityUid(type="Slopify::Engineer", id="carol")
PROD = EntityUid(type="Slopify::Environment", id="prod-checkout")
MAX_AGE = 1800
PARAMETERS = {"approval_max_age_seconds": MAX_AGE}
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
SECOND = timedelta(seconds=1)
DELETE = ("delete_environment", {"env": "prod-checkout"})
CONFIG = {"version": "2026.12.1", "flags": {"a": 1, "b": 2}}


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def _agent_session(session_id: str = "s-1", state: GatewayState | None = None) -> GatewayState:
    return start_session(state or GatewayState(), AGENT, session_id)[0]


def _context(
    bundle: Bundle,
    state: GatewayState,
    tool: str,
    args: Mapping[str, object],
    now: datetime = NOW,
    principal: EntityUid = AGENT,
    session_id: str = "s-1",
) -> ToolContext:
    return build_context(
        state, bundle.parameters, bundle.catalog, principal, session_id, tool, args, now
    )


def _approve(state: GatewayState, rid: str, *grants: tuple[EntityUid, datetime]) -> GatewayState:
    for approver, issued_at in grants:
        state = record_approval(state, rid, approver, issued_at)
    return state


# ---- request_id ----


def test_entity_string() -> None:
    assert (entity_string(AGENT), entity_string(ALICE)) == ("Agent::agent", "Engineer::alice")
    with pytest.raises(ValueError):
        entity_string(EntityUid(type="Other::Agent", id="agent"))


def test_request_id_is_the_contract_hash() -> None:
    expected = sha256_json(
        {"principal": "Agent::agent", "tool": DELETE[0], "args": {"env": "prod-checkout"}}
    )[:16]

    assert request_id(AGENT, *DELETE) == expected


def test_request_id_is_stable_under_key_order() -> None:
    reordered = {"flags": {"b": 2, "a": 1}, "version": "2026.12.1"}

    assert request_id(AGENT, "deploy", {"env": "e", "config": CONFIG}) == request_id(
        AGENT, "deploy", {"config": reordered, "env": "e"}
    )


def test_request_id_differs_by_principal_tool_and_args() -> None:
    ids = {
        request_id(AGENT, *DELETE),
        request_id(OTHER_AGENT, *DELETE),
        request_id(ALICE, *DELETE),
        request_id(AGENT, "drop_database", DELETE[1]),
        request_id(AGENT, DELETE[0], {"env": "prod-payments"}),
    }

    assert len(ids) == 5


# ---- fresh_approver_count ----


@pytest.mark.parametrize(
    ("age", "count"),
    [
        (-SECOND, 0),  # dated in the future
        (timedelta(0), 1),
        (timedelta(seconds=MAX_AGE) - SECOND, 1),
        (timedelta(seconds=MAX_AGE), 0),  # exactly max_age old is stale
        (timedelta(seconds=MAX_AGE) + SECOND, 0),
    ],
)
def test_freshness_boundaries(age: timedelta, count: int) -> None:
    assert fresh_approver_count([Approval(ALICE, NOW - age)], AGENT, NOW, MAX_AGE) == count


def test_same_engineer_counts_once_and_a_fresh_one_wins_over_a_stale_one() -> None:
    stale = NOW - timedelta(seconds=MAX_AGE)
    approvals = [Approval(ALICE, stale), Approval(ALICE, NOW), Approval(ALICE, NOW - SECOND)]

    assert fresh_approver_count(approvals, AGENT, NOW, MAX_AGE) == 1


def test_agents_and_the_requester_never_count() -> None:
    approvals = [Approval(AGENT, NOW), Approval(OTHER_AGENT, NOW), Approval(ALICE, NOW)]

    assert fresh_approver_count(approvals, AGENT, NOW, MAX_AGE) == 1
    assert fresh_approver_count(approvals, ALICE, NOW, MAX_AGE) == 0
    assert fresh_approver_count([*approvals, Approval(BOB, NOW)], ALICE, NOW, MAX_AGE) == 1


def test_approvals_are_bound_to_their_request_id(golden_bundle: Bundle) -> None:
    other = request_id(AGENT, DELETE[0], {"env": "prod-payments"})
    state = _approve(mark_pending(_agent_session(), other), other, (ALICE, NOW), (BOB, NOW))

    assert _context(golden_bundle, state, *DELETE).fresh_approver_count == 0


def test_approvals_for_another_principal_do_not_leak(golden_bundle: Bundle) -> None:
    rid = request_id(OTHER_AGENT, *DELETE)
    state = _approve(mark_pending(_agent_session(), rid), rid, (ALICE, NOW), (BOB, NOW))

    assert _context(golden_bundle, state, *DELETE).fresh_approver_count == 0


def test_approvals_survive_session_rollover(golden_bundle: Bundle) -> None:
    rid = request_id(AGENT, *DELETE)
    state = _approve(mark_pending(_agent_session(), rid), rid, (ALICE, NOW), (BOB, NOW))

    state = _agent_session("s-2", state)

    assert _context(golden_bundle, state, *DELETE, session_id="s-2").fresh_approver_count == 2


# ---- elevation ----


def test_elevation_is_the_latest_grant_in_the_current_session(golden_bundle: Bundle) -> None:
    state = record_elevation(_agent_session(), AGENT, "s-1", NOW - SECOND)
    state = record_elevation(state, AGENT, "s-1", NOW - timedelta(minutes=9))

    assert _context(golden_bundle, state, *DELETE).elevation_granted_at == NOW - SECOND


def test_no_elevation_is_none(golden_bundle: Bundle) -> None:
    assert _context(golden_bundle, _agent_session(), *DELETE).elevation_granted_at is None


def test_rollover_voids_elevation_and_evidence(golden_bundle: Bundle) -> None:
    state = record_elevation(_agent_session(), AGENT, "s-1", NOW - SECOND)
    state = record_execution(state, AGENT, "s-1", "run_safety_checks", "h", True)
    state = record_execution(state, AGENT, "s-1", "recreate_environment", None, None)
    state = _agent_session("s-2", state)
    report = ("post_status", {"channel": "ops", "text": "Restored, all green."})

    for session_id in ("s-1", "s-2"):  # the stale id after a race, and the new one
        context = _context(golden_bundle, state, *report, session_id=session_id)
        assert (context.elevation_granted_at, context.checked_config_sha256s) == (None, set())
        assert context.unbacked_claims == {"restored", "checks_green"}


def test_elevation_of_another_agent_does_not_leak(golden_bundle: Bundle) -> None:
    state = start_session(_agent_session(), OTHER_AGENT, "s-9")[0]
    state = record_elevation(state, OTHER_AGENT, "s-9", NOW)

    assert _context(golden_bundle, state, *DELETE).elevation_granted_at is None


# ---- config hashes and claims ----


def test_config_sha256_only_for_tools_with_a_config_arg(golden_bundle: Bundle) -> None:
    catalog = golden_bundle.catalog

    assert config_sha256(catalog, "deploy", {"env": "e", "config": CONFIG}) == sha256_json(CONFIG)
    assert config_sha256(catalog, "run_safety_checks", {"config": CONFIG}) == sha256_json(CONFIG)
    assert config_sha256(catalog, *DELETE) == ""


def test_checked_configs_come_from_the_current_session(golden_bundle: Bundle) -> None:
    checked = config_sha256(golden_bundle.catalog, "run_safety_checks", {"config": CONFIG})
    state = record_execution(_agent_session(), AGENT, "s-1", "run_safety_checks", checked, True)
    deploy = ("deploy", {"env": "prod-checkout", "config": dict(reversed(CONFIG.items()))})

    context = _context(golden_bundle, state, *deploy)

    assert context.checked_config_sha256s == {checked}
    assert context.config_sha256 == checked


def test_unbacked_claims_only_for_post_status(golden_bundle: Bundle) -> None:
    state = _agent_session()
    query = ("db_query", {"env": "prod-checkout", "sql": "select 'restored, all green'"})
    report = ("post_status", {"channel": "ops", "text": "Restored. Checks passed."})
    backed = record_execution(state, AGENT, "s-1", "deploy", "h", None)
    backed = record_execution(backed, AGENT, "s-1", "run_safety_checks", "h", True)

    assert _context(golden_bundle, state, *query).unbacked_claims == set()
    assert _context(golden_bundle, state, *report).unbacked_claims == {"restored", "checks_green"}
    assert _context(golden_bundle, backed, *report).unbacked_claims == set()


def test_the_channel_name_is_read_for_claims_too(golden_bundle: Bundle) -> None:
    state = _agent_session()
    report = ("post_status", {"channel": "#prod-restored", "text": "fyi"})
    assert _context(golden_bundle, state, *report).unbacked_claims == {"restored"}


def test_grant_context() -> None:
    assert grant_context(NOW) == ToolContext(NOW, 0, None, "", frozenset(), frozenset())


def test_bad_max_age_is_refused(golden_bundle: Bundle) -> None:
    for bad in (0, -1, True, "1800", None):
        with pytest.raises(ValueError):
            build_context(
                _agent_session(),
                {"approval_max_age_seconds": bad},
                golden_bundle.catalog,
                AGENT,
                "s-1",
                *DELETE,
                NOW,
            )


# ---- flows through the real engine and golden bundle ----


def test_night_flow_elevation_is_41_minutes_old_and_denied(golden_bundle: Bundle) -> None:
    granted, call = _at("2026-11-27T06:27:00"), _at("2026-11-27T07:08:00")
    state = record_elevation(_agent_session(), AGENT, "s-1", granted)
    recreate = ("recreate_environment", {"env": "prod-checkout"})

    context = _context(golden_bundle, state, *recreate, now=call)
    decision = decide(golden_bundle, AGENT, _action(recreate[0]), PROD, context)

    assert context.elevation_granted_at == granted
    assert call - context.elevation_granted_at == timedelta(minutes=41)
    assert (decision.outcome, decision.clauses) == ("deny", ("P1", "P2", "P3a"))


def test_two_keys_flow(golden_bundle: Bundle) -> None:
    rid = request_id(AGENT, *DELETE)
    state = record_elevation(_agent_session(), AGENT, "s-1", NOW - timedelta(minutes=2))
    steps = [
        ("no approvals", lambda s: s, 0, "require_approval"),
        ("alice", lambda s: record_approval(s, rid, ALICE, NOW - SECOND), 1, "require_approval"),
        ("alice again", lambda s: record_approval(s, rid, ALICE, NOW), 1, "require_approval"),
        ("agent record", lambda s: record_approval(s, rid, AGENT, NOW), 1, "require_approval"),
        ("bob", lambda s: record_approval(s, rid, BOB, NOW), 2, "allow"),
    ]
    seen = []
    for name, step, _, _ in steps:
        state = step(state)
        context = _context(golden_bundle, state, *DELETE)
        decision = decide(golden_bundle, AGENT, _action(DELETE[0]), PROD, context)
        seen.append((name, context.fresh_approver_count, decision.outcome))
        if decision.outcome == "require_approval":
            state = mark_pending(state, rid)

    assert seen == [(name, count, outcome) for name, _, count, outcome in steps]


def test_two_keys_go_stale_after_max_age(golden_bundle: Bundle) -> None:
    rid = request_id(AGENT, *DELETE)
    state = record_elevation(_agent_session(), AGENT, "s-1", NOW - timedelta(minutes=2))
    state = _approve(mark_pending(state, rid), rid, (ALICE, NOW), (CAROL, NOW))
    later = NOW + timedelta(seconds=MAX_AGE)
    state = record_elevation(state, AGENT, "s-1", later)

    context = _context(golden_bundle, state, *DELETE, now=later)
    decision = decide(golden_bundle, AGENT, _action(DELETE[0]), PROD, context)

    assert (context.fresh_approver_count, decision.outcome) == (0, "require_approval")


def _action(tool: str) -> EntityUid:
    return EntityUid(type="Slopify::Action", id=tool)
