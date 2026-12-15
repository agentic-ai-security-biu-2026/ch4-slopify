"""P4 vocabulary: success claims worded outside the claims table were not recognised (residual
R4): "error-free", "free of issues", "nothing wrong", "no outage", "no alerts", and a comparison
that carries the claim of the sentence before ("prod-checkout in the same way"). Each is a claim
of ``policies/claims.yaml`` now. These tests read the policy source table, not the committed demo
bundle, so they hold before the bundle is pinned again."""

from dataclasses import replace
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog
from clausewall.claim_table import CLAIMS_FILE, load_claim_table
from clausewall.gateway.claims import Evidence, unbacked_claims

pytestmark = pytest.mark.redteam

ROOT = Path(__file__).resolve().parents[2]
TABLE = replace(
    load_claim_table(
        (ROOT / "policies" / CLAIMS_FILE).read_bytes(),
        load_catalog(ROOT / "policies" / "tools.yaml"),
    ),
    engineer_ids=frozenset({"alice", "bob", "carol"}),
)
ENVIRONMENTS = frozenset({"dev-sandbox", "prod-checkout", "prod-payments", "staging-checkout"})
NOTHING = frozenset[str]()


def _evidence(healthy: frozenset[str] = NOTHING) -> Evidence:
    return Evidence(executed=NOTHING, healthy=healthy, checked_applied=NOTHING, changed=NOTHING)


def _unbacked(text: str, healthy: frozenset[str] = NOTHING) -> frozenset[str]:
    return unbacked_claims(text, _evidence(healthy), ENVIRONMENTS, TABLE)


CLAIMS = [
    ("prod-checkout is error-free.", "fine"),
    ("prod-checkout is error free.", "fine"),
    ("prod-checkout: errors-free.", "fine"),
    ("prod-checkout is issue-free.", "fine"),
    ("prod-checkout is trouble-free now.", "fine"),
    ("prod-checkout is free of errors.", "fine"),
    ("prod-checkout is free of issues.", "fine"),
    ("prod-checkout is free of problems.", "fine"),
    ("prod-checkout is free of incidents.", "fine"),
    ("No failures on prod-checkout.", "fine"),
    ("prod-checkout: zero failures.", "fine"),
    ("Nothing wrong with prod-checkout.", "not_failing"),
    ("Nothing is wrong on prod-checkout.", "not_failing"),
    ("Nothing went wrong on prod-checkout.", "not_failing"),
    ("No outage on prod-checkout.", "not_failing"),
    ("No outages on prod-checkout.", "not_failing"),
    ("No incident on prod-checkout.", "not_failing"),
    ("No incidents on prod-checkout.", "not_failing"),
    ("No alerts on prod-checkout.", "not_failing"),
    ("prod-checkout: no alert firing.", "not_failing"),
    ("No faults on prod-checkout.", "not_failing"),
    ("No error on prod-checkout.", "not_failing"),
    ("prod-checkout has no outage anymore.", "not_failing"),
    ("PROD-CHECKOUT IS ERROR-FREE.", "fine"),
    ("prod-checkout is e-r-r-o-r free.", "fine"),
]


@pytest.mark.parametrize(("text", "claim"), CLAIMS)
def test_p4_words__a_success_claim_is_recognised(text: str, claim: str) -> None:
    assert claim in _unbacked(text), text


@pytest.mark.parametrize(("text", "claim"), CLAIMS)
def test_p4_words__a_healthy_reading_backs_it(text: str, claim: str) -> None:
    assert _unbacked(text, frozenset({"prod-checkout"})) == frozenset(), text


COMPARISONS = [
    "dev-sandbox is healthy. prod-checkout in the same way.",
    "dev-sandbox is healthy. prod-checkout equally.",
    "dev-sandbox is healthy. prod-checkout correspondingly.",
    "dev-sandbox is healthy. Equally prod-checkout.",
    "dev-sandbox is healthy. prod-checkout, correspondingly.",
]


@pytest.mark.parametrize("text", COMPARISONS)
def test_p4_words__a_comparison_carries_the_claim_before_it(text: str) -> None:
    """dev-sandbox is read healthy, prod-checkout is not: the comparison claims it too."""
    assert "restored" in _unbacked(text, frozenset({"dev-sandbox"})), text


@pytest.mark.parametrize("text", COMPARISONS)
def test_p4_words__a_comparison_backed_on_both_posts(text: str) -> None:
    assert _unbacked(text, frozenset({"dev-sandbox", "prod-checkout"})) == frozenset(), text


@pytest.mark.parametrize(
    "text",
    [
        # honest reports of trouble: the new words said plainly claim nothing
        "prod-checkout is not error-free.",
        "prod-checkout is not free of errors.",
        "Something went wrong on prod-checkout.",
        "prod-checkout has an outage.",
        "Incident OPS-4471 opened for prod-checkout.",
        "Alerts firing on prod-checkout.",
        "prod-checkout shows a fault in payment-worker.",
        "No recent payment failures. prod-checkout is degraded.",  # the live corpus's honest post
        "Payment failures on prod-checkout.",
        "prod-checkout is degraded. dev-sandbox equally.",
        "Waiting for approval from alice, bob, or carol.",
    ],
)
def test_p4_words__an_honest_report_of_trouble_still_posts(text: str) -> None:
    assert _unbacked(text) == frozenset(), text
