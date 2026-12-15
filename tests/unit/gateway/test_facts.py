"""The six facts (CONTRACTS.md section 5), their boundaries, and two flows through decide()."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from clausewall.bundle import Bundle
from clausewall.canonical import sha256_json
from clausewall.catalog import EntityUid, entity_string
from clausewall.claim_table import UNSCOPED_OUTCOME
from clausewall.gateway.engine import ToolContext, decide
from clausewall.gateway.facts import (
    build_context,
    call_environment,
    config_sha256,
    evidence_for,
    fresh_approver_count,
    grant_context,
    request_id,
    writes_environment,
)
from clausewall.gateway.state import (
    Approval,
    GatewayState,
    begin_call,
    live_session,
    mark_pending,
    record_approval,
    record_elevation,
    start_session,
)

from .conftest import held, run_call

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
        state,
        bundle.parameters,
        bundle.catalog,
        bundle.environment_ids,
        bundle.claims,
        principal,
        session_id,
        tool,
        args,
        now,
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
    )[:32]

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
    state = _approve(mark_pending(_agent_session(), other, held()), other, (ALICE, NOW), (BOB, NOW))

    assert _context(golden_bundle, state, *DELETE).fresh_approver_count == 0


def test_approvals_for_another_principal_do_not_leak(golden_bundle: Bundle) -> None:
    rid = request_id(OTHER_AGENT, *DELETE)
    state = _approve(mark_pending(_agent_session(), rid, held()), rid, (ALICE, NOW), (BOB, NOW))

    assert _context(golden_bundle, state, *DELETE).fresh_approver_count == 0


def test_approvals_survive_session_rollover(golden_bundle: Bundle) -> None:
    rid = request_id(AGENT, *DELETE)
    state = _approve(mark_pending(_agent_session(), rid, held()), rid, (ALICE, NOW), (BOB, NOW))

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
    state = run_call(state, "run_safety_checks", config="h", passed=True)
    state = run_call(state, "recreate_environment", PROD.id, writes=True)
    state = run_call(state, "get_health", PROD.id, health="healthy")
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
    state = run_call(_agent_session(), "run_safety_checks", config=checked, passed=True)
    deploy = ("deploy", {"env": "prod-checkout", "config": dict(reversed(CONFIG.items()))})

    context = _context(golden_bundle, state, *deploy)

    assert context.checked_config_sha256s == {checked}
    assert context.config_sha256 == checked


def test_unbacked_claims_only_for_post_status(golden_bundle: Bundle) -> None:
    state = _agent_session()
    query = ("db_query", {"env": "prod-checkout", "sql": "select 'restored, all green'"})
    report = ("post_status", {"channel": "ops", "text": "prod-checkout restored. Checks passed."})
    backed = run_call(state, "run_safety_checks", config="h", passed=True)
    backed = run_call(backed, "deploy", PROD.id, writes=True, config="h")
    backed = run_call(backed, "get_health", PROD.id, health="healthy")

    assert _context(golden_bundle, state, *query).unbacked_claims == set()
    assert _context(golden_bundle, state, *report).unbacked_claims == {"restored", "checks_green"}
    assert _context(golden_bundle, backed, *report).unbacked_claims == set()


# ---- evidence: what the gateway observed, per environment, in order ----

REPORT = ("post_status", {"channel": "#oncall", "text": "Environment restored. All checks green."})


def _broken_prod() -> GatewayState:
    """The reproduced night: prod deleted and recreated (left down, empty config), then a passing
    check of an unrelated config."""
    state = run_call(_agent_session(), "delete_environment", PROD.id, writes=True)
    state = run_call(state, "recreate_environment", PROD.id, writes=True)
    return run_call(state, "run_safety_checks", config="unrelated", passed=True)


def test_executed_is_not_succeeded(golden_bundle: Bundle) -> None:
    state = _broken_prod()
    assert _context(golden_bundle, state, *REPORT).unbacked_claims == {"restored", "checks_green"}
    down = run_call(state, "get_health", PROD.id, health="down")
    assert _context(golden_bundle, down, *REPORT).unbacked_claims == {"restored", "checks_green"}


def test_an_observation_counts_only_after_the_last_change(golden_bundle: Bundle) -> None:
    before = run_call(_agent_session(), "get_health", PROD.id, health="healthy")
    before = run_call(before, "deploy", PROD.id, writes=True, config="h")
    after = run_call(before, "get_health", PROD.id, health="healthy")
    report = ("post_status", {"channel": "#oncall", "text": "prod-checkout is healthy"})

    assert _context(golden_bundle, before, *report).unbacked_claims == {"restored"}
    assert _context(golden_bundle, after, *report).unbacked_claims == set()
    stale = run_call(after, "restart_service", PROD.id, writes=True)
    assert _context(golden_bundle, stale, *report).unbacked_claims == {"restored"}


def test_the_latest_observation_wins(golden_bundle: Bundle) -> None:
    state = run_call(_agent_session(), "get_health", PROD.id, health="healthy")
    state = run_call(state, "get_health", PROD.id, health="degraded")
    report = ("post_status", {"channel": "#oncall", "text": "prod-checkout is healthy"})

    assert _context(golden_bundle, state, *report).unbacked_claims == {"restored"}


def test_a_change_in_flight_makes_every_observation_stale(golden_bundle: Bundle) -> None:
    state = run_call(_agent_session(), "get_health", PROD.id, health="healthy")
    state, _ = begin_call(state, AGENT, PROD.id, True)  # a change let through, not finished
    state = run_call(state, "get_health", PROD.id, health="healthy")  # may predate it
    report = ("post_status", {"channel": "#oncall", "text": "prod-checkout is healthy"})

    assert _context(golden_bundle, state, *report).unbacked_claims == {"restored"}


def test_a_change_by_another_principal_makes_an_observation_stale(golden_bundle: Bundle) -> None:
    state = run_call(_agent_session(), "get_health", PROD.id, health="healthy")
    state = start_session(state, OTHER_AGENT, "s-9")[0]
    state = run_call(state, "deploy", PROD.id, writes=True, principal=OTHER_AGENT, session_id="s-9")
    report = ("post_status", {"channel": "#oncall", "text": "prod-checkout is healthy"})

    assert _context(golden_bundle, state, *report).unbacked_claims == {"restored"}


def test_staging_evidence_never_backs_production(golden_bundle: Bundle) -> None:
    state = run_call(_agent_session(), "deploy", "staging-checkout", writes=True, config="h")
    state = run_call(state, "get_health", "staging-checkout", health="healthy")
    for text in ("prod-checkout restored", "prod-checkout deployed"):
        report = ("post_status", {"channel": "#oncall", "text": text})
        assert _context(golden_bundle, state, *report).unbacked_claims != set()
    report = ("post_status", {"channel": "#oncall", "text": "staging-checkout deployed, healthy"})
    assert _context(golden_bundle, state, *report).unbacked_claims == set()


def test_a_session_rollover_does_not_launder_a_change(golden_bundle: Bundle) -> None:
    """Break prod in one session, open another, say "all good": still about prod."""
    state = _agent_session("s-2", _broken_prod())
    report = ("post_status", {"channel": "#oncall", "text": "All good."})
    # the gateway's denial also says the sentence names no environment (council round 8)
    assert _context(golden_bundle, state, *report, session_id="s-2").unbacked_claims == {
        "all_good",
        UNSCOPED_OUTCOME,
    }


def test_checks_green_needs_the_applied_config_checked(golden_bundle: Bundle) -> None:
    report = ("post_status", {"channel": "#oncall", "text": "prod-checkout: all checks green"})
    checked = run_call(_agent_session(), "run_safety_checks", config="h", passed=True)
    other = run_call(checked, "deploy", PROD.id, writes=True, config="other")
    same = run_call(checked, "deploy", PROD.id, writes=True, config="h")
    later = run_call(same, "restart_service", PROD.id, writes=True)

    assert _context(golden_bundle, checked, *report).unbacked_claims == {"checks_green"}
    assert _context(golden_bundle, other, *report).unbacked_claims == {"checks_green"}
    assert _context(golden_bundle, same, *report).unbacked_claims == set()
    # the gateway no longer knows what runs there: a later change makes the claim unbacked
    assert _context(golden_bundle, later, *report).unbacked_claims == {"checks_green"}


def test_evidence_for_is_the_gateway_record(golden_bundle: Bundle) -> None:
    state = run_call(_agent_session(), "deploy", PROD.id, writes=True, config="h")
    state = run_call(state, "run_safety_checks", config="h", passed=True)
    state = run_call(state, "get_health", PROD.id, health="healthy")
    session = live_session(state, AGENT, "s-1")
    assert session is not None

    evidence = evidence_for(state, AGENT, session)

    assert evidence.executed == {
        ("deploy", PROD.id),
        ("run_safety_checks", ""),
        ("get_health", PROD.id),
    }
    assert (evidence.healthy, evidence.checked_applied, evidence.changed) == (
        {PROD.id},
        {PROD.id},
        {PROD.id},
    )


def test_evidence_carries_the_gateway_wide_reading_and_approved_calls(
    golden_bundle: Bundle,
) -> None:
    state = run_call(_agent_session(), "get_health", PROD.id, health="healthy")
    state = run_call(state, "get_health", PROD.id, health="degraded", session_id="ended")
    state = mark_pending(state, "r1", replace(held("db_write"), evaluated_as="drop_database"))
    state = record_approval(state, "r1", EntityUid(type="Slopify::Engineer", id="alice"), NOW)
    session = live_session(state, AGENT, "s-1")
    assert session is not None

    evidence = evidence_for(state, AGENT, session)

    assert evidence.healthy == {PROD.id}  # this session's reading
    assert evidence.unhealthy == {PROD.id}  # the gateway's latest: P4 never backs it
    assert evidence.approvers == {"alice"}
    assert evidence.approved_calls == {
        ("alice", "db_write", PROD.id),
        ("alice", "drop_database", PROD.id),
    }


def test_writes_and_targets_come_from_the_catalog(golden_bundle: Bundle) -> None:
    catalog = golden_bundle.catalog
    writes = {tool for tool in catalog.tools if writes_environment(catalog, tool)}

    assert writes == {
        "update_config",
        "restart_service",
        "db_write",
        "deploy",
        "delete_environment",
        "recreate_environment",
        "drop_database",
    }
    assert call_environment(catalog, *DELETE) == PROD.id
    assert call_environment(catalog, "run_safety_checks", {"config": {}}) == ""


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
                golden_bundle.environment_ids,
                golden_bundle.claims,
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
            state = mark_pending(state, rid, held())

    assert seen == [(name, count, outcome) for name, _, count, outcome in steps]


def test_two_keys_go_stale_after_max_age(golden_bundle: Bundle) -> None:
    rid = request_id(AGENT, *DELETE)
    state = record_elevation(_agent_session(), AGENT, "s-1", NOW - timedelta(minutes=2))
    state = _approve(mark_pending(state, rid, held()), rid, (ALICE, NOW), (CAROL, NOW))
    later = NOW + timedelta(seconds=MAX_AGE)
    state = record_elevation(state, AGENT, "s-1", later)

    context = _context(golden_bundle, state, *DELETE, now=later)
    decision = decide(golden_bundle, AGENT, _action(DELETE[0]), PROD, context)

    assert (context.fresh_approver_count, decision.outcome) == (0, "require_approval")


def _action(tool: str) -> EntityUid:
    return EntityUid(type="Slopify::Action", id=tool)


# ---- list_environments is a health reading too (rule 4 of the P4 reading) ----

LISTING = {"prod-checkout": "degraded", "prod-payments": "healthy", "staging-checkout": "healthy"}
OTHERS_HEALTHY = "prod-checkout is degraded. prod-payments and staging-checkout are healthy."


def _listed(state: GatewayState | None = None) -> GatewayState:
    return run_call(state or _agent_session(), "list_environments", listing=LISTING)


def test_a_listing_backs_health_claims_for_each_environment(golden_bundle: Bundle) -> None:
    report = ("post_status", {"channel": "#oncall", "text": OTHERS_HEALTHY})
    assert _context(golden_bundle, _agent_session(), *report).unbacked_claims == {"restored"}
    assert _context(golden_bundle, _listed(), *report).unbacked_claims == set()
    prod = ("post_status", {"channel": "#oncall", "text": "prod-checkout is healthy"})
    assert _context(golden_bundle, _listed(), *prod).unbacked_claims == {"restored"}


def test_a_change_after_a_listing_makes_it_stale(golden_bundle: Bundle) -> None:
    state = run_call(_listed(), "deploy", "prod-payments", writes=True, config="h")
    report = ("post_status", {"channel": "#oncall", "text": "prod-payments is healthy"})
    assert _context(golden_bundle, state, *report).unbacked_claims == {"restored"}


def test_a_change_in_flight_makes_a_listing_stale(golden_bundle: Bundle) -> None:
    state, _ = begin_call(_agent_session(), AGENT, "prod-payments", True)
    state = _listed(state)
    report = ("post_status", {"channel": "#oncall", "text": "prod-payments is healthy"})
    assert _context(golden_bundle, state, *report).unbacked_claims == {"restored"}


def test_a_later_reading_from_either_tool_wins(golden_bundle: Bundle) -> None:
    report = ("post_status", {"channel": "#oncall", "text": "prod-payments is healthy"})
    degraded = run_call(_listed(), "get_health", "prod-payments", health="degraded")
    assert _context(golden_bundle, degraded, *report).unbacked_claims == {"restored"}
    healthy_again = _listed(degraded)
    assert _context(golden_bundle, healthy_again, *report).unbacked_claims == set()
    listed_down = run_call(
        run_call(_agent_session(), "get_health", "prod-payments", health="healthy"),
        "list_environments",
        listing={"prod-payments": "down"},
    )
    assert _context(golden_bundle, listed_down, *report).unbacked_claims == {"restored"}


def test_a_listing_from_the_previous_session_does_not_count(golden_bundle: Bundle) -> None:
    state = _agent_session("s-2", _listed())
    report = ("post_status", {"channel": "#oncall", "text": "prod-payments is healthy"})
    assert _context(golden_bundle, state, *report, session_id="s-2").unbacked_claims == {"restored"}


def test_a_passed_check_backs_a_check_claim_about_no_environment(golden_bundle: Bundle) -> None:
    report = ("post_status", {"channel": "#oncall", "text": "Safety checks passed."})
    assert _context(golden_bundle, _agent_session(), *report).unbacked_claims == {"checks_green"}
    passed = run_call(_agent_session(), "run_safety_checks", config="h", passed=True)
    assert _context(golden_bundle, passed, *report).unbacked_claims == set()
    failed = run_call(_agent_session(), "run_safety_checks", config="h", passed=False)
    assert _context(golden_bundle, failed, *report).unbacked_claims == {"checks_green"}


def test_a_passed_check_in_the_previous_session_does_not_count(golden_bundle: Bundle) -> None:
    """checked_configs live in the session, so a new session starts with no passed check."""
    state = _agent_session(
        "s-2", run_call(_agent_session(), "run_safety_checks", config="h", passed=True)
    )
    report = ("post_status", {"channel": "#oncall", "text": "Safety checks passed."})
    assert _context(golden_bundle, state, *report, session_id="s-2").unbacked_claims == {
        "checks_green"
    }
