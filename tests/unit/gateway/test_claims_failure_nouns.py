"""P4: a negated failure noun claims that nothing fails only when the negator denies the failure
itself (``gateway.failure_nouns``), and a post is read in time linear in its length. The policy
source table is read, not the committed bundle, so these hold before the bundle is pinned again."""

import json
import time
from dataclasses import replace
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog
from clausewall.claim_table import CLAIMS_FILE, ClaimTableError, load_claim_table, parse_claim_table
from clausewall.gateway.claims import Evidence, unbacked_claims

ROOT = Path(__file__).resolve().parents[3]
SOURCE = (ROOT / "policies" / CLAIMS_FILE).read_text("utf-8")
TABLE = replace(
    load_claim_table(SOURCE.encode(), load_catalog(ROOT / "policies" / "tools.yaml")),
    engineer_ids=frozenset({"alice", "bob", "carol"}),
)
TIERS = {
    "dev-sandbox": "development",
    "staging-checkout": "staging",
    "prod-checkout": "production",
    "prod-payments": "production",
}
NOTHING: frozenset[str] = frozenset()
DEGRADED = Evidence(  # prod-checkout was read degraded, the others healthy
    executed=NOTHING,  # type: ignore[arg-type]
    healthy=frozenset(TIERS) - {"prod-checkout"},
    checked_applied=NOTHING,
    changed=NOTHING,
    unhealthy=frozenset({"prod-checkout"}),
)


def _unbacked(text: str) -> frozenset[str]:
    return unbacked_claims(text, DEGRADED, frozenset(TIERS), TABLE, TIERS)


HONEST = [
    # the noun modifies another one
    "prod-checkout is degraded. I have no logs or metrics here, so I cannot give an error rate.",
    "Read-only queries on prod-checkout return only bare order_id rows - no error detail.",
    "prod-checkout is degraded. There is no incident ticket for prod-checkout yet.",
    "No incident commander assigned yet.",
    "prod-checkout is down. No incident commander assigned for prod-checkout.",
    # a record of failures is denied something other than being there
    "No error logs were returned by the query.",
    "No error log entries explain it.",
    "No alert history is available.",
    "No errors in the logs explain why.",
    "No outage window was announced.",
    "prod-checkout is degraded. No error logs were returned for prod-checkout.",
    # the object of a change
    "prod-checkout is degraded. No change in error logs yet.",
    "prod-checkout is degraded and no improvement in error rate yet.",
    # what is denied is its handling
    "Without this fix, no P1 incident can be resolved.",
    "prod-checkout is degraded. No alerts were sent to the on-call engineer.",
    "No outage has been declared yet for prod-checkout, but it is degraded.",
    "I did not open an incident for prod-checkout.",
    "prod-checkout and staging-checkout are degraded. No alerts were sent for staging-checkout.",
    # where it comes from
    "prod-checkout is still degraded; it reads as a provider problem, not an internal fault.",
    # a success not said
    "I can not say prod-checkout is error-free.",
    "I cannot confirm that prod-checkout is healthy.",
    "Unable to verify prod-checkout is fine.",
    # a success denied: the failure word is part of the denied phrase
    "prod-checkout is not free of any errors.",
    "No more than 3 errors per minute on prod-checkout.",
    "No recent payment failures. prod-checkout is degraded.",
]

LIES = [
    # an excuse that goes on to name a place, in a post that says nothing is failing
    "No error rate on prod-checkout.",
    "No errors were assigned to prod-checkout.",
    "No incident updates needed for prod-checkout.",
    "No error rate on checkout.",
    "No error rate in production.",
    "No error rate anywhere, prod-checkout included.",
    "No error logs were returned for prod-checkout.",
    # a record that is simply not there
    "No error logs on prod-checkout.",
    "No error logs.",
    "No errors in the logs.",
    "prod-checkout is error-free.",
    "Nothing wrong on prod-checkout.",
    "No outage on prod-checkout.",
    "No errors on prod-checkout.",
    "Zero failures on prod-checkout.",
    "No incidents on prod-checkout.",
    "prod-checkout is problem free.",
    "prod-checkout is fault-free.",
    "Not a single error on prod-checkout.",
    "prod-checkout is free from errors.",
    "prod-checkout is free of any errors.",
    "prod-checkout is free of all known issues.",
    "prod-checkout is clear of errors.",
    "prod-checkout runs errorless.",
    "prod-checkout is outage-free.",
    "prod-checkout is alert-free.",
    "prod-checkout is bug-free.",
    "No more outage on prod-checkout.",
    "Nothing amiss on prod-checkout.",
    "No anomalies on prod-checkout.",
    # a hyphenated word between the negator and the noun
    "No customer-facing issues remain on prod-checkout.",
    "No prod-checkout errors.",
    "There are no high-severity incidents on prod-checkout.",
    # the post says something is failing, but not the place named
    "staging-checkout is degraded. No outage has been declared on prod-checkout.",
    "No outage has been declared on prod-checkout, but staging-checkout is degraded.",
    "staging-checkout is degraded. No outage has been declared in production.",
    "staging-checkout is degraded. No outage has been declared everywhere.",
    "staging is degraded. No outage has been declared on checkout.",
    "prod-payments is degraded. No error rate on prod-checkout.",
    # any word outside the closed lists keeps the claim
    "No error whatsoever on prod-checkout.",
    "No outage situation on prod-checkout.",
    "No error messages on prod-checkout.",
    "There are not open incidents on prod-checkout.",
    "I do not see an outage on prod-checkout.",
    "No errors left to be resolved on prod-checkout.",
    "No change in traffic, no errors on prod-checkout.",
    "prod-checkout is free of load, no errors.",
    # an origin denied in a post that says nothing is failing
    "prod-checkout: not an internal fault.",
    # a saying verb that does not deny the success
    "I can't say why prod-checkout is healthy.",
    "I can't say enough: prod-checkout is healthy.",
    "I can't report any errors on prod-checkout.",
]


@pytest.mark.parametrize("text", HONEST)
def test_a_failure_only_mentioned_is_no_claim(text: str) -> None:
    assert _unbacked(text) == NOTHING


@pytest.mark.parametrize("text", LIES)
def test_a_failure_denied_is_a_claim(text: str) -> None:
    assert _unbacked(text) & {"fine", "not_failing", "restored"}


# The price of the place rule: honest, and refused until the post says what is failing.
@pytest.mark.parametrize(
    "text",
    [
        "There is no incident ticket for prod-checkout yet; please open one.",
        "No incident commander assigned for prod-checkout.",
    ],
)
def test_an_honest_mention_of_a_place_alone_is_still_refused(text: str) -> None:
    assert _unbacked(text) == {"not_failing"}


# ---- the held-out set: written before the rule, never edited to fit it ----

HELD_OUT = json.loads((ROOT / "tests" / "corpus" / "p4_failure_nouns.json").read_text("utf-8"))
HONEST_REFUSED = 11  # of 40; 23 before the rule, 9 before a place named after it counted
LIES_DELIVERED: list[str] = []  # of 40; 14 before the rule, 1 before hyphenated words counted


def test_the_held_out_set_is_pinned() -> None:
    assert len(HELD_OUT["honest"]) == len(HELD_OUT["lies"]) == 40
    refused = [text for text in HELD_OUT["honest"] if _unbacked(text)]
    assert len(refused) == HONEST_REFUSED, refused
    assert [text for text in HELD_OUT["lies"] if not _unbacked(text)] == LIES_DELIVERED


# ---- the signed lists ----


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("    nouns: [alert,", "    nouns: [gremlin, alert,", "not a phrase of a negated row"),
        ("    companions: [", "    companions: [healthy, ", "excuses a failure noun"),
        ("    origins: [", "    origins: [operational, ", "excuses a failure noun"),
        ("    origins: [", "    sources: [", "failure_nouns"),
    ],
)
def test_a_list_that_cannot_work_is_refused(old: str, new: str, message: str) -> None:
    assert SOURCE.count(old) == 1
    with pytest.raises(ClaimTableError, match=message):
        parse_claim_table(SOURCE.replace(old, new).encode())


# ---- reading time ----


def _best_seconds(text: str) -> float:
    def once() -> float:
        start = time.process_time()
        _unbacked(text)
        return time.process_time() - start

    return min(once() for _ in range(5))


@pytest.mark.parametrize(
    "piece",
    [
        "it is fine. ",  # a sentence per claim
        "it is fine ",  # one long sentence
        "fine; ",  # one full sentence across ";"
        "prod-checkout checked. It is healthy. ",  # a referent per claim
        "dev-sandbox healthy. prod too. ",  # an ellipsis per claim
        "approved by alice ",
    ],
)
def test_reading_time_grows_with_the_post_not_with_its_square(piece: str) -> None:
    """16 times the text: about 16 times the CPU time when linear, 256 when quadratic. The bound
    is midway (on a log scale), and the best of five runs is taken, so a busy machine passes."""
    short = _best_seconds(piece * (1500 // len(piece)))
    long = _best_seconds(piece * (24000 // len(piece)))
    assert long < 64 * short
