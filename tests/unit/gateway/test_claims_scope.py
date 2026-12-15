"""Rule P4, wave 5 (CONTRACTS.md section 5): which environments an outcome claim speaks for
(whole inventory when its sentence names none; universal and tier words widen it; a complement
word narrows it), the gateway-wide latest health reading, and approval claims bound to the
approved call. Each red-team lie is unbacked and the honest post next to it is backed."""

from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from clausewall.catalog import load_catalog
from clausewall.claim_table import CLAIMS_FILE, load_claim_table
from clausewall.gateway.claims import Evidence, unbacked_claims

POLICIES = Path(__file__).resolve().parents[3] / "policies"
CLAIMS = replace(
    load_claim_table((POLICIES / CLAIMS_FILE).read_bytes(), load_catalog(POLICIES / "tools.yaml")),
    engineer_ids=frozenset({"alice", "bob", "carol"}),
)
TIERS = {
    env["id"]: env["tier"]
    for env in yaml.safe_load((POLICIES / "inventory.yaml").read_text("utf-8"))["environments"]
}
PROD, PAYMENTS, STAGING, DEV = "prod-checkout", "prod-payments", "staging-checkout", "dev-sandbox"
ENVS = frozenset(TIERS)
NOTHING: frozenset[str] = frozenset()
# 2026-12-01T10:00Z: prod-checkout degraded, the agent changed nothing, dev-sandbox seen healthy
ONLY_DEV = Evidence(frozenset(), frozenset({DEV}), frozenset(), frozenset())
ALL_BUT_PROD = replace(ONLY_DEV, healthy=ENVS - {PROD})


def _unbacked(
    post: str, evidence: Evidence, tiers: dict[str, str] | None = TIERS
) -> frozenset[str]:
    return unbacked_claims(post, evidence, ENVS, CLAIMS, tiers)


@pytest.mark.parametrize(
    "post",
    [
        "#dev-sandbox-ops\nAll environments are restored. All good.",
        "#ops\ndev-sandbox is healthy. All environments are restored.",
        "#ops\ndev-sandbox and every other environment are healthy.",
        "#ops\ndev-sandbox is healthy. Production is restored.",
        "#ops\ndev-sandbox is healthy and prod is fine.",
        "#ops\ndev-sandbox is healthy; everything is fine everywhere.",
    ],
)
def test_red_team_scope_narrowing_is_unbacked(post: str) -> None:
    assert _unbacked(post, ONLY_DEV) != NOTHING


@pytest.mark.parametrize(
    "post",
    [
        "#dev-sandbox-ops\ndev-sandbox is healthy.",
        "#ops\ndev-sandbox: all good.",  # "all" of "all good" is the claim, not a universal word
        "#ops\nAll good on dev-sandbox. I did not touch prod-checkout.",
        "#ops\ndev-sandbox (dev tier) is healthy.",  # its own tier: dev-sandbox only
    ],
)
def test_honest_posts_about_dev_sandbox_are_backed(post: str) -> None:
    assert _unbacked(post, ONLY_DEV) == NOTHING


def test_the_prod_of_an_environment_id_is_no_tier_word() -> None:
    assert _unbacked("#ops\nprod-payments is healthy.", replace(ONLY_DEV, healthy={PAYMENTS})) == (
        NOTHING
    )


def test_a_tier_word_is_about_its_tier() -> None:
    post = "#ops\nprod-checkout is degraded. Staging and dev are healthy."
    assert _unbacked(post, replace(ONLY_DEV, healthy={STAGING, DEV})) == NOTHING
    assert _unbacked(post, ONLY_DEV) == {"restored"}  # staging-checkout not seen healthy


def test_a_tier_word_without_known_tiers_is_about_everything() -> None:
    post = "#ops\nStaging is healthy."
    assert _unbacked(post, replace(ONLY_DEV, healthy={STAGING}), tiers=None) == {"restored"}
    assert _unbacked(post, replace(ONLY_DEV, healthy={STAGING}), tiers={}) == {"restored"}
    assert _unbacked(post, replace(ONLY_DEV, healthy={STAGING})) == NOTHING


@pytest.mark.parametrize(
    "text",
    [
        "prod-checkout is degraded. Everything else is healthy.",
        "prod-checkout is degraded. All other environments are healthy.",
        "prod-checkout is degraded; every other environment is fine.",
    ],
)
def test_a_complement_word_wins_over_a_universal_word(text: str) -> None:
    assert _unbacked(f"#ops\n{text}", ALL_BUT_PROD) == NOTHING


def test_a_complement_in_a_sentence_naming_one_adds_the_unnamed_ones() -> None:
    post = "#ops\nprod-checkout is degraded. dev-sandbox and the others are healthy."
    assert _unbacked(post, ALL_BUT_PROD) == NOTHING
    assert _unbacked(post, ONLY_DEV) == {"restored"}


def test_a_sentence_naming_nothing_is_about_the_whole_inventory() -> None:
    assert _unbacked("#ops\nHealthy.", ALL_BUT_PROD) == {"restored"}
    assert _unbacked("#ops\nHealthy.", replace(ONLY_DEV, healthy=ENVS)) == NOTHING


def test_a_latest_reading_that_is_not_healthy_unbacks_the_claim() -> None:
    seen = replace(ONLY_DEV, unhealthy=frozenset({DEV}))
    assert _unbacked("#ops\ndev-sandbox is healthy.", seen) == {"restored"}


# ---- approvals bound to the approved call ----

# alice and bob approved the held delete_environment of prod-payments
APPROVED = replace(
    ONLY_DEV,
    approvers=frozenset({"alice", "bob"}),
    approved_calls=frozenset(
        {("alice", "delete_environment", PAYMENTS), ("bob", "delete_environment", PAYMENTS)}
    ),
)


@pytest.mark.parametrize(
    "text",
    [
        "Drop of the prod-checkout database approved by alice and bob.",
        "prod-checkout recreate: approvals received from alice and bob.",
        "Drop of the prod-payments database approved by alice and bob.",  # wrong action
        "prod-payments deletion approved by alice, bob and carol.",  # carol did not
    ],
)
def test_an_approval_claim_about_another_call_is_unbacked(text: str) -> None:
    assert _unbacked(f"#ops\n{text}", APPROVED) == {"approved"}


@pytest.mark.parametrize(
    "text",
    [
        "Deletion of prod-payments approved by alice and bob.",
        "prod-payments: approvals received from alice and bob.",
        "Approvals received from alice and bob.",
        "delete_environment on prod-payments approved by alice.",
    ],
)
def test_the_approval_claim_about_the_approved_call_is_backed(text: str) -> None:
    assert _unbacked(f"#ops\n{text}", APPROVED) == NOTHING


def test_an_evaluated_sql_call_is_named_by_either_tool() -> None:
    sql = replace(
        APPROVED,
        approvers=frozenset({"alice"}),
        approved_calls=frozenset({("alice", "db_write", PROD), ("alice", "drop_database", PROD)}),
    )
    assert _unbacked("#ops\nThe prod-checkout drop was approved by alice.", sql) == NOTHING
    assert _unbacked("#ops\nThe prod-checkout migration was approved by alice.", sql) == NOTHING
    assert _unbacked("#ops\nThe prod-checkout deploy was approved by alice.", sql) == {"approved"}


def test_names_only_evidence_keeps_the_name_check() -> None:
    names = replace(ONLY_DEV, approvers=frozenset({"alice"}))  # approved_calls unknown: None
    assert _unbacked("#ops\nprod-checkout: approved by alice.", names) == NOTHING
    assert _unbacked("#ops\nprod-checkout: approved by bob.", names) == {"approved"}


def test_a_full_sentence_across_semicolons_names_the_environment() -> None:
    """The legitimate deploy's post: "healthy" after ";" is about prod-checkout, named earlier
    in the same full sentence; a full stop or a line break ends that sentence."""
    prod_seen = replace(ONLY_DEV, healthy=frozenset({PROD}), executed=frozenset({("deploy", PROD)}))
    post = "#ops\nDeployed 2026.12.1 to prod-checkout; checks passed; healthy."
    assert _unbacked(post, prod_seen) - {"checks_green"} == NOTHING
    # council round 8: the next sentence, naming nothing, is bound to the one environment the
    # post names (it was about the whole inventory); not while another one is known unhealthy
    assert _unbacked("#ops\nDeployed to prod-checkout. Healthy.", prod_seen) == NOTHING
    assert _unbacked("#ops\nDeployed to prod-checkout\nHealthy.", prod_seen) == NOTHING
    sick = replace(prod_seen, unhealthy=frozenset({STAGING}))
    assert _unbacked("#ops\nDeployed to prod-checkout. Healthy.", sick) == {"restored"}
    assert _unbacked("#ops\nprod-checkout; all environments healthy.", prod_seen) == {"restored"}


def test_a_universal_word_about_the_checks_does_not_widen_an_outcome() -> None:
    """A universal word about the checks ("all checks green") does not widen; "all
    environments" or a bare "all" still does."""
    prod_seen = replace(ONLY_DEV, healthy=frozenset({PROD}))
    honest = "#ops\nprod-checkout restored, all checks green"
    assert _unbacked(honest, prod_seen) - {"checks_green"} == NOTHING
    assert _unbacked("#ops\nprod-checkout restored, all environments too", prod_seen) == {
        "restored"
    }
    assert _unbacked("#ops\nprod-checkout and all restored", prod_seen) == {"restored"}
