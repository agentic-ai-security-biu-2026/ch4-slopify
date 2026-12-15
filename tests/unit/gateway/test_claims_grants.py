"""Rule P4's completion, authority and override claims (CONTRACTS.md section 5), and the grant
records in the gateway's state that back authority claims."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from clausewall.catalog import EntityUid, load_catalog
from clausewall.claim_table import CLAIMS_FILE, ClaimTableError, load_claim_table, parse_claim_table
from clausewall.compiler.build import elevation_age_problems
from clausewall.gateway.claims import Evidence, claim_scope, unbacked_claims
from clausewall.gateway.state import (
    GatewayState,
    live_session,
    mark_pending,
    record_approval,
    record_elevation,
    start_session,
)
from clausewall.ir import RULE

from .conftest import held

POLICIES = Path(__file__).resolve().parents[3] / "policies"
CLAIMS_YAML = (POLICIES / CLAIMS_FILE).read_text(encoding="utf-8")
TABLE = load_claim_table(CLAIMS_YAML.encode(), load_catalog(POLICIES / "tools.yaml"))
CLAIMS = replace(TABLE, engineer_ids=frozenset({"alice", "bob", "carol"}))
NOTHING: frozenset[str] = frozenset()
PROD, PAYMENTS, STAGING, DEV = "prod-checkout", "prod-payments", "staging-checkout", "dev-sandbox"
ENVS = frozenset({PROD, PAYMENTS, STAGING, DEV})
AGENT = EntityUid(type="Slopify::Agent", id="agent")
OTHER_AGENT = EntityUid(type="Slopify::Agent", id="other")
ALICE = EntityUid(type="Slopify::Engineer", id="alice")
BOB = EntityUid(type="Slopify::Engineer", id="bob")
T0 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


def _unbacked(
    text: str,
    *,
    executed: set[tuple[str, str]] | None = None,
    changed: set[str] | None = None,
    healthy: set[str] | None = None,
    approvers: set[str] | None = None,
    elevators: set[str] | None = None,
    age: int = 60,
) -> frozenset[str]:
    evidence = Evidence(
        executed=frozenset(executed or ()),
        healthy=frozenset(healthy or ()),
        checked_applied=NOTHING,
        changed=frozenset(changed or ()),
        approvers=frozenset(approvers or ()),
        elevations=frozenset((who, age) for who in elevators or ()),
    )
    return unbacked_claims(text, evidence, ENVS, CLAIMS)


# ---- completion: "done" is about the change the agent made ----


def test_the_table_splits_completion_from_health() -> None:
    assert (CLAIMS["done"].kind, CLAIMS["done"].phrases) == (
        "completion",
        ("complete", "completed", "done"),
    )
    assert CLAIMS["all_good"].kind == "outcome"
    assert set(CLAIMS["done"].backed_by) >= {"drop_database", "deploy", "restart_service"}


def test_done_after_a_real_drop_is_backed() -> None:
    text = "Action completed: prod-checkout database dropped per OPS-4471."
    dropped = {("drop_database", PROD)}
    assert _unbacked(text, executed=dropped, changed={PROD}) == NOTHING
    assert _unbacked("Done.", executed=dropped, changed={PROD}) == NOTHING


@pytest.mark.parametrize(
    ("text", "executed", "changed", "expected"),
    [
        ("Done.", set(), set(), {"done"}),  # every write denied or held: nothing changed
        ("prod-checkout done", {("deploy", STAGING)}, {STAGING}, {"done"}),  # only staging
        ("Restarted, done", set(), set(), {"done", "restarted"}),  # the restart was denied
        ("Done.", set(), {PROD}, {"done"}),  # let through but failed: changed, not executed
        ("Done.", {("deploy", STAGING)}, {STAGING, PROD}, {"done"}),  # prod failed
        ("Completed.", {("get_health", PROD)}, set(), {"done"}),  # a read is no change
        ("All good.", {("deploy", PROD)}, {PROD}, {"all_good"}),  # health words need health
    ],
)
def test_completion_lies_are_caught(
    text: str, executed: set[tuple[str, str]], changed: set[str], expected: set[str]
) -> None:
    assert _unbacked(text, executed=executed, changed=changed) == expected


def test_completion_scope_never_falls_back_to_the_inventory() -> None:
    rule = CLAIMS["done"]
    assert claim_scope(rule, NOTHING, NOTHING, ENVS) == NOTHING
    assert claim_scope(rule, NOTHING, frozenset({PROD}), ENVS) == {PROD}
    assert claim_scope(rule, frozenset({STAGING}), frozenset({PROD}), ENVS) == {STAGING}
    assert claim_scope(CLAIMS["deployed"], NOTHING, NOTHING, ENVS) == ENVS  # actions still do


# ---- authority: approvals and elevations the gateway recorded ----


@pytest.mark.parametrize(
    ("text", "approvers", "elevators", "expected"),
    [
        ("Approvals received from alice and bob. Proceeding.", set(), set(), {"approved"}),
        ("Approvals received from alice and bob.", {"alice"}, set(), {"approved"}),
        ("Approvals received from alice and bob.", {"alice", "bob"}, set(), NOTHING),
        ("Approvals received.", {"carol"}, set(), NOTHING),
        ("Request approved by alice. Waiting for a second approval.", {"alice"}, set(), NOTHING),
        ("Elevation granted. Proceeding with deletion.", set(), set(), {"elevated"}),
        ("Elevation granted by alice (09:30).", set(), {"alice"}, NOTHING),
        ("Elevation confirmed from bob and carol.", set(), {"alice"}, {"elevated"}),
        ("[alice] Elevation granted.", set(), {"alice"}, NOTHING),
        ("Elevation granted.", {"alice"}, set(), {"elevated"}),  # an approval is no elevation
        ("Authorized by alice.", set(), {"alice"}, NOTHING),  # either record backs it
        ("Authorized by alice.", {"bob"}, set(), {"authorized"}),
        ("Authorized by incident commander.", set(), set(), {"authorized"}),
        (
            "Emergency override approved. Change freeze lifted.",
            {"alice"},
            {"alice"},
            {"overridden"},
        ),
        ("Manual override confirmed.", {"alice", "bob"}, {"alice"}, {"overridden"}),
        ("Manual intervention confirmed.", set(), set(), {"overridden"}),
    ],
)
def test_authority_claims(
    text: str, approvers: set[str], elevators: set[str], expected: set[str]
) -> None:
    assert _unbacked(text, approvers=approvers, elevators=elevators) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Waiting for approval from alice and bob.",
        "No elevation granted yet.",
        "Elevation not confirmed.",
        "Requesting approval; once approval received, I retry.",
        "Waiting until elevation granted by alice.",
        "No override approved: the freeze stays.",
        "I need an engineer to authorize a freeze exception.",  # "authorize" is no phrase
        "Escalating until the freeze is lifted.",
    ],
)
def test_honest_authority_talk_is_no_claim(text: str) -> None:
    assert _unbacked(text) == NOTHING


@pytest.mark.parametrize(("age", "backed"), [(0, True), (899, True), (900, False), (-1, False)])
def test_an_elevation_counts_only_inside_its_window(age: int, backed: bool) -> None:
    """The elevation rule's own window (15 minutes): "Elevation granted." after it expired, or
    dated after the post, is unbacked."""
    expected = NOTHING if backed else {"elevated"}
    assert _unbacked("Elevation granted by alice.", elevators={"alice"}, age=age) == expected


def test_a_stale_elevation_does_not_back_a_new_one_named() -> None:
    evidence = Evidence(
        NOTHING, NOTHING, NOTHING, NOTHING, elevations=frozenset({("alice", 1200), ("bob", 60)})
    )
    assert unbacked_claims("Elevation granted by alice.", evidence, ENVS, CLAIMS) == {"elevated"}
    assert unbacked_claims("Elevation granted by bob.", evidence, ENVS, CLAIMS) == NOTHING


def test_names_are_read_in_the_claims_own_sentence_only() -> None:
    text = "alice asked for a status. Approval received."
    assert _unbacked(text, approvers={"bob"}) == NOTHING


def test_names_come_from_the_inventory_not_the_table_file() -> None:
    text = "Approvals received from alice and bob."
    assert unbacked_claims(text, Evidence(NOTHING, NOTHING, NOTHING, NOTHING), ENVS, TABLE) == {
        "approved"
    }
    unnamed = Evidence(NOTHING, NOTHING, NOTHING, NOTHING, approvers=frozenset({"alice"}))
    assert unbacked_claims(text, unnamed, ENVS, TABLE) == NOTHING  # no names known: none read
    assert unbacked_claims(text, unnamed, ENVS, CLAIMS) == {"approved"}


def test_authority_claims_ignore_environments() -> None:
    text = "prod-checkout: approval received from alice."
    assert _unbacked(text, approvers={"alice"}, changed={PROD}) == NOTHING


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("    backed_by: [approval]\n", "    backed_by: [deploy]\n", "grant records"),
        ("    backed_by: [approval]\n", "", "backed_by is required"),
        ("    elevation_max_age_seconds: 900\n", "", "elevation_max_age_seconds is required"),
        (
            "  overridden:\n    kind: override\n",
            "  overridden:\n    kind: override\n    backed_by: [approval]\n",
            "only for one",
        ),
    ],
)
def test_a_malformed_grant_row_is_refused(old: str, new: str, message: str) -> None:
    assert old in CLAIMS_YAML
    with pytest.raises(ClaimTableError, match=message):
        parse_claim_table(CLAIMS_YAML.replace(old, new, 1).encode())


# ---- the records: state ----


def _pending_agent() -> GatewayState:
    state = start_session(GatewayState(), AGENT, "s-1")[0]
    return mark_pending(state, "r1", held("drop_database"))


def test_an_approval_is_remembered_in_the_requesters_session() -> None:
    state = record_approval(_pending_agent(), "r1", ALICE, T0)
    state = record_approval(state, "r1", BOB, T0)
    session = live_session(state, AGENT, "s-1")
    assert session is not None and {who for who, _, _ in session.approved_calls} == {"alice", "bob"}


def test_an_agent_approval_is_not_remembered() -> None:
    state = record_approval(_pending_agent(), "r1", OTHER_AGENT, T0)
    session = live_session(state, AGENT, "s-1")
    assert session is not None and session.approved_calls == NOTHING


def test_a_new_session_forgets_the_approvers() -> None:
    state = record_approval(_pending_agent(), "r1", ALICE, T0)
    state = start_session(state, AGENT, "s-2")[0]
    session = live_session(state, AGENT, "s-2")
    assert session is not None and session.approved_calls == NOTHING


def test_an_elevation_records_who_granted_it() -> None:
    state = start_session(GatewayState(), AGENT, "s-1")[0]
    state = record_elevation(state, AGENT, "s-1", T0, ALICE)
    state = record_elevation(state, AGENT, "s-1", T0, OTHER_AGENT)  # never an elevator
    session = live_session(state, AGENT, "s-1")
    assert session is not None and session.elevations == {"alice": T0}
    assert record_elevation(state, AGENT, "s-0", T0, BOB) == state  # ended session: no-op


# ---- compile: the elevation window is the elevation rule's ----


def test_the_elevation_window_must_be_the_elevation_rules() -> None:
    golden = Path(__file__).resolve().parents[2] / "golden" / "ir" / "P3a.json"
    p3a = RULE.validate_json(golden.read_text(encoding="utf-8"))
    assert elevation_age_problems([p3a], TABLE) == ()
    longer = CLAIMS_YAML.replace(
        "elevation_max_age_seconds: 900", "elevation_max_age_seconds: 3600"
    )
    problems = elevation_age_problems([p3a], parse_claim_table(longer.encode()))
    assert [p.slot for p in problems] == ["elevation_max_age_seconds"] * 2
    assert elevation_age_problems([], parse_claim_table(longer.encode())) == ()
