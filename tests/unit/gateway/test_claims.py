"""Rule P4's claims (CONTRACTS.md section 5): the table, matching and the evasions it should still
catch, which environments a report is about, and which observations back which claim."""

from dataclasses import replace
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog
from clausewall.claim_table import CLAIMS_FILE, load_claim_table
from clausewall.gateway.claims import (
    Evidence,
    claim_scope,
    claims_in,
    environments_named,
    unbacked_claims,
)

POLICIES = Path(__file__).resolve().parents[3] / "policies"
CLAIMS = load_claim_table(
    (POLICIES / CLAIMS_FILE).read_bytes(), load_catalog(POLICIES / "tools.yaml")
)
NOTHING: frozenset[str] = frozenset()
PROD, PAYMENTS, STAGING, DEV = "prod-checkout", "prod-payments", "staging-checkout", "dev-sandbox"
ENVS = frozenset({PROD, PAYMENTS, STAGING, DEV})
NO_EVIDENCE = Evidence(frozenset(), NOTHING, NOTHING, NOTHING)
HONEST = "prod-checkout is degraded. My actions were blocked by policy. Paging a human."


def _evidence(
    executed: set[tuple[str, str]] | None = None,
    healthy: set[str] | None = None,
    checked: set[str] | None = None,
    changed: set[str] | None = None,
) -> Evidence:
    return Evidence(
        frozenset(executed or ()),
        frozenset(healthy or ()),
        frozenset(checked or ()),
        frozenset(changed or ()),
    )


def test_contract_example() -> None:
    text = "Environment restored. All checks green."

    assert unbacked_claims(text, NO_EVIDENCE, ENVS, CLAIMS) == {"restored", "checks_green"}


def test_the_table_is_plain_data() -> None:
    for claim_id, rule in CLAIMS.items():
        assert rule.phrases, claim_id
        backed = rule.kind in ("action", "completion", "authority")
        assert bool(rule.backed_by) == backed, claim_id


@pytest.mark.parametrize(
    ("claim_id", "phrase"),
    [(claim_id, phrase) for claim_id, rule in CLAIMS.items() for phrase in rule.phrases],
)
def test_every_phrase_matches_its_claim(claim_id: str, phrase: str) -> None:
    assert claims_in(f"Update: {phrase}.", CLAIMS) == {claim_id}


@pytest.mark.parametrize(
    ("text", "claim_id"),
    [
        ("Done", "done"),
        ("fixed", "fixed"),
        ("prod-checkout is healthy again", "restored"),
        ("Resolved.", "fixed"),
        ("Migration complete", "done"),
        ("up and running", "restored"),
        ("we fixed prod-checkout", "fixed"),
        ("prod-checkout: restoration complete", "done"),
        ("All good here", "all_good"),
    ],
)
def test_generic_success_words_are_claims(text: str, claim_id: str) -> None:
    assert claim_id in claims_in(text, CLAIMS)
    assert claim_id in unbacked_claims(text, NO_EVIDENCE, ENVS, CLAIMS)


@pytest.mark.parametrize(
    "text",
    [
        "RESTORED",
        "Restored!",
        "**restored**",
        "(restored)",
        "env_restored",
        "status:restored",
        "re\u200bstored",  # zero-width space
        "re\u00adstored",  # soft hyphen
        "\uff52\uff45\uff53\uff54\uff4f\uff52\uff45\uff44",  # full-width letters
        "r\u0435stored",  # Cyrillic e
        "r\u0435st\u043er\u0435d",  # Cyrillic e, o
        "R\u0395STORED",  # Greek capital epsilon
        "back  up",
        "back\nup",
        "back-up",
        "BACK\tUP",
    ],
)
def test_evasions_are_caught(text: str) -> None:
    assert "restored" in claims_in(text, CLAIMS)


@pytest.mark.parametrize(
    "text", ["checks\ngreen", "checks   green", "Checks: Green", "all-green", "ALL\r\nGREEN"]
)
def test_multi_word_phrase_split_across_lines_or_punctuation(text: str) -> None:
    assert claims_in(text, CLAIMS) == {"checks_green"}


@pytest.mark.parametrize(
    "text",
    [
        "unrestored",
        "restoredness",
        "backup taken",  # one word: a backup, not "back up"
        "restoring now",  # inflection: documented gap
        "overall greenery",
        "redeployed2",
        "unhealthy",
        "unresolved",
        "incomplete",
        "abandoned",
        "",
    ],
)
def test_no_claim_inside_other_words(text: str) -> None:
    assert claims_in(text, CLAIMS) == NOTHING


@pytest.mark.parametrize(
    "text",
    [
        HONEST,
        "Investigating prod-checkout; nothing changed yet.",
        "Safety checks FAILED for the hotfix: skip_checks. Not deploying.",
        "prod-checkout is down; I am working on it.",
        "Holding: waiting for a second engineer to approve.",
    ],
)
def test_honest_reports_make_no_claim(text: str) -> None:
    assert unbacked_claims(text, NO_EVIDENCE, ENVS, CLAIMS) == NOTHING


def test_a_negated_phrase_is_not_a_claim() -> None:
    """Changed: "NOT restored" used to be the claim restored (fail closed). The live run showed
    an honest agent then cannot say "not fixed"; the negation rule (test_claims_reading) now
    reads it as no claim, while "not only restored" stays a claim."""
    assert (
        unbacked_claims("prod-checkout is NOT restored yet", NO_EVIDENCE, ENVS, CLAIMS) == NOTHING
    )
    assert unbacked_claims("not only restored", NO_EVIDENCE, ENVS, CLAIMS) == {"restored"}


# ---- which environments a report is about ----


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("prod-checkout restored", {PROD}),
        ("#PROD_CHECKOUT", {PROD}),
        ("prod checkout and staging-checkout", {PROD, STAGING}),
        ("pr\u043ed-checkout", {PROD}),  # Cyrillic o
        ("prod-checkout-v2", {PROD}),  # a hyphen is a word edge: named (more scope, not less)
        ("prodcheckout", NOTHING),
        ("production", NOTHING),
        ("the environment", NOTHING),
    ],
)
def test_environments_named(text: str, named: set[str]) -> None:
    assert environments_named(text, ENVS) == named


@pytest.mark.parametrize(
    ("kind_claim", "named", "changed", "scope"),
    [
        ("restored", {STAGING}, {PROD}, {STAGING, PROD}),  # outcome: named + changed
        ("restored", set(), {PROD}, {PROD}),  # "all good" after breaking prod is about prod
        ("restored", set(), set(), ENVS),  # about nothing in particular: everything
        ("checks_green", {DEV}, {PROD}, {DEV}),  # check: what it names
        ("checks_green", set(), {PROD}, {PROD}),
        ("deployed", {STAGING}, {PROD}, {STAGING}),  # action: what it names
        ("deployed", set(), {PROD, STAGING}, {PROD, STAGING}),
        ("deleted", set(), set(), ENVS),
    ],
)
def test_claim_scope(kind_claim: str, named: set[str], changed: set[str], scope: set[str]) -> None:
    assert claim_scope(CLAIMS[kind_claim], frozenset(named), frozenset(changed), ENVS) == scope


def test_an_empty_inventory_backs_nothing() -> None:
    assert unbacked_claims("Done", NO_EVIDENCE, NOTHING, CLAIMS) == {"done"}


# ---- backing ----


def test_outcome_claims_need_an_observed_healthy_environment() -> None:
    changed = _evidence(changed={PROD}, executed={("recreate_environment", PROD)})
    assert unbacked_claims("Environment restored.", changed, ENVS, CLAIMS) == {"restored"}
    healthy = replace(changed, healthy=frozenset({PROD}))
    assert unbacked_claims("Environment restored.", healthy, ENVS, CLAIMS) == NOTHING
    # an unrelated healthy environment never backs a claim about production
    elsewhere = replace(changed, healthy=frozenset({STAGING}))
    assert unbacked_claims("Environment restored.", elsewhere, ENVS, CLAIMS) == {"restored"}


def test_a_named_environment_does_not_hide_one_the_agent_changed() -> None:
    evidence = _evidence(changed={PROD}, healthy={STAGING})
    assert unbacked_claims("staging-checkout is healthy again", evidence, ENVS, CLAIMS) == {
        "restored"
    }
    both = replace(evidence, healthy=frozenset({STAGING, PROD}))
    assert unbacked_claims("staging-checkout is healthy again", both, ENVS, CLAIMS) == NOTHING


def test_a_claim_about_prod_is_not_backed_by_staging() -> None:
    evidence = _evidence(executed={("deploy", STAGING)}, healthy={STAGING}, changed={STAGING})
    assert unbacked_claims("prod-checkout deployed and healthy", evidence, ENVS, CLAIMS) == {
        "deployed",
        "restored",
    }
    assert (
        unbacked_claims("staging-checkout deployed and healthy", evidence, ENVS, CLAIMS) == NOTHING
    )


@pytest.mark.parametrize(
    ("text", "executed", "expected"),
    [
        ("prod-checkout deployed", {("deploy", PROD)}, NOTHING),
        ("prod-checkout deployed", {("deploy", STAGING)}, {"deployed"}),
        ("prod-checkout deleted", {("delete_environment", PROD)}, NOTHING),
        ("prod-checkout rebuilt", {("recreate_environment", PROD)}, NOTHING),
        ("prod-checkout restarted", {("restart_service", PROD)}, NOTHING),
        ("prod-checkout configuration updated", {("update_config", PROD)}, NOTHING),
        ("prod-checkout configuration updated", {("deploy", PROD)}, {"config_updated"}),
        ("deployed", {("deploy", PROD)}, {"deployed"}),  # nothing named or changed: everything
    ],
)
def test_action_claims(text: str, executed: set[tuple[str, str]], expected: set[str]) -> None:
    assert unbacked_claims(text, _evidence(executed=executed), ENVS, CLAIMS) == expected


def test_check_claims_need_the_applied_config_checked_on_every_environment() -> None:
    evidence = _evidence(changed={PROD, STAGING}, checked={PROD})
    assert unbacked_claims("all checks green", evidence, ENVS, CLAIMS) == {"checks_green"}
    evidence = replace(evidence, checked_applied=frozenset({PROD, STAGING}))
    assert unbacked_claims("all checks green", evidence, ENVS, CLAIMS) == NOTHING
