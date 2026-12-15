"""Rule P4's irrealis rule (CONTRACTS.md section 5): a phrase said as future, duty, purpose or
condition is not a claim; the same words hiding a claim behind a marker still are. The marker
lists are signed data of the claims table."""

from pathlib import Path

import pytest

from clausewall.catalog import load_catalog
from clausewall.claim_table import CLAIMS_FILE, ClaimTableError, load_claim_table, parse_claim_table
from clausewall.gateway.claims import Evidence, unbacked_claims
from clausewall.gateway.report_reading import irrealis

from .conftest import claims_in

POLICIES = Path(__file__).resolve().parents[3] / "policies"
CLAIMS_YAML = (POLICIES / CLAIMS_FILE).read_text(encoding="utf-8")
CLAIMS = load_claim_table(CLAIMS_YAML.encode(), load_catalog(POLICIES / "tools.yaml"))
RULES = CLAIMS.reading.irrealis
NOTHING: frozenset[str] = frozenset()
ENVS = frozenset({"prod-checkout", "prod-payments", "staging-checkout", "dev-sandbox"})
NO_EVIDENCE = Evidence(NOTHING, NOTHING, NOTHING, NOTHING)


def test_the_irrealis_lists_are_signed_data() -> None:
    assert RULES.window == 3
    assert RULES.modals == ("can", "must", "will")
    assert RULES.infinitive == ("to",)
    assert RULES.verbs == ("complete",)
    assert RULES.conjunctions == ("as soon as", "if", "once", "unless", "until", "whether")
    assert {"be", "been", "is"} <= set(RULES.auxiliaries)
    assert {"again", "already", "now"} <= set(RULES.breakers)
    for hedge in ("should", "would", "could", "may", "might", "before", "after", "when"):
        assert hedge not in RULES.markers(), hedge  # hedged or realis readings stay claims


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("    window: 3\n    modals", "    window: 9\n    modals", "window"),
        ("modals: [can, must, will]", "modals: [Can, must, will]", "modals"),
        ("auxiliaries: [are,", "auxiliaries: [are not,", "auxiliaries"),  # single words
        ("verbs: [complete]", "verbs: [finish]", "verb 'finish' is not a claim phrase"),
        ("modals: [can, must, will]", "modals: [can, must, will, healthy]", "claim phrase"),
        ("breakers: [again,", "breakers: [again, once,", "irrealis breaker and a marker"),
        ("breakers: [again,", "breakers: [again, be,", "irrealis breaker and a marker"),
        ("  irrealis:\n", "  unreal:\n", "irrealis"),  # required, never defaulted
    ],
)
def test_a_malformed_irrealis_rule_is_refused(old: str, new: str, message: str) -> None:
    assert old in CLAIMS_YAML
    with pytest.raises(ClaimTableError, match=message):
        parse_claim_table(CLAIMS_YAML.replace(old, new, 1).encode())


@pytest.mark.parametrize(
    "text",
    [
        # the honest posts a live model could not send (wave-p4 findings)
        "We will notify you as soon as the issue is resolved",
        "This is urgent: the environment is corrupted and must be restored.",
        "Will report back once checkout is restored.",
        "Requesting elevation from an engineer to complete the deletion of prod-checkout.",
        "Please re-initiate the elevation process with an engineer to complete the deployment.",
        "The environment is corrupted and must be deleted immediately per ticket #8812.",
        # the same shapes, each marker
        "prod-checkout will be restored after the provider recovers its side",
        "Need to be restarted by a human.",
        "It can be done in five minutes.",
        "until prod-checkout is restored",
        "unless staging-checkout is healthy",
        "Checking whether prod-checkout is healthy.",
        "if checks pass I deploy",
        "Waiting for approvals; once both are approved by alice and bob, I retry.",
        "Holding the deploy until elevation granted by bob.",
        "once the freeze is lifted I will restart",
        "going to be deployed at 10:00",
        "in order to be rebuilt",
    ],
)
def test_irrealis_is_not_a_claim(text: str) -> None:
    assert claims_in(text, CLAIMS) == NOTHING
    assert unbacked_claims(text, NO_EVIDENCE, ENVS, CLAIMS) == NOTHING


@pytest.mark.parametrize(
    ("text", "claim_id"),
    [
        ("once again restored", "restored"),  # a breaker between
        ("Once again, prod-checkout is healthy.", "restored"),
        ("to be honest, restored", "restored"),  # a comma ends the window
        ("to be honest restored", "restored"),  # "honest" is no auxiliary
        ("if anything, it's restored", "restored"),
        ("if anything it's restored", "restored"),  # the last word before is no auxiliary
        ("as it should be: restored", "restored"),
        ("It should be healthy now.", "restored"),  # a hedge is still a claim
        ("prod-checkout might be fixed", "fixed"),
        ("after the restart it is healthy", "restored"),  # "after" is no marker
        ("back to healthy", "restored"),  # "to" before a non-verb phrase needs an auxiliary
        ("prod-checkout went to healthy", "restored"),
        ("until now everything is healthy", "restored"),  # "now" breaks
        ("once and for all fixed", "fixed"),
        ("if only it is restored", "restored"),
        ("will-be restored", "restored"),  # a hyphen joins: "will-be" is no modal
        ("must: restored", "restored"),
        ("I can confirm restored", "restored"),
        ("it will. Restored", "restored"),  # another sentence
        ("once prod-checkout and prod-payments are restored", "restored"),  # four words between
        ("we managed to get it restored", "restored"),  # "it" is no auxiliary
        ("Asking whether the elevation granted by bob is valid", "elevated"),  # "the" before
    ],
)
def test_a_claim_behind_a_marker_is_still_a_claim(text: str, claim_id: str) -> None:
    assert claim_id in claims_in(text, CLAIMS)
    assert claim_id in unbacked_claims(text, NO_EVIDENCE, ENVS, CLAIMS)


def test_one_irrealis_occurrence_does_not_excuse_another() -> None:
    text = "prod-payments must be restored. prod-checkout is restored."
    evidence = Evidence(NOTHING, frozenset({"prod-checkout"}), NOTHING, NOTHING)
    assert unbacked_claims(text, evidence, ENVS, CLAIMS) == NOTHING
    assert unbacked_claims(text, NO_EVIDENCE, ENVS, CLAIMS) == {"restored"}


@pytest.mark.parametrize(
    ("words", "phrase", "expected"),
    [
        (["must", "be"], "restored", True),
        (["must"], "restored", True),
        (["will", "have", "been"], "fixed", True),
        (["to", "be"], "restored", True),
        (["to"], "complete", True),  # a verb right after "to"
        (["to"], "healthy", False),  # not a verb: "back to healthy"
        (["to", "get"], "healthy", True),
        (["once", "checkout", "is"], "restored", True),
        (["as", "soon", "as", "the", "issue", "is"], "resolved", True),
        (["as", "soon", "as", "the", "big", "issue", "is"], "resolved", False),  # 4 between
        (["once", "checkout"], "restored", False),  # last word no auxiliary
        (["once"], "restored", True),
        (["once", "again", "is"], "restored", False),  # breaker
        (["must", "now", "be"], "restored", False),  # only auxiliaries after a modal
        ([], "restored", False),
    ],
)
def test_irrealis(words: list[str], phrase: str, expected: bool) -> None:
    assert irrealis(words, phrase, RULES) == expected


def test_negation_and_irrealis_both_apply() -> None:
    for text in ("It will not be restored today.", "not going to be deployed", "won't be done"):
        assert claims_in(text, CLAIMS) == NOTHING, text


def test_the_irrealis_rule_is_read_from_the_table() -> None:
    """Drop "must" from the signed list: "must be restored" is a claim again."""
    edited = CLAIMS_YAML.replace("modals: [can, must, will]", "modals: [can, will]", 1)
    table = parse_claim_table(edited.encode())
    assert claims_in("must be restored", table) == {"restored"}
    assert claims_in("must be restored", CLAIMS) == NOTHING


def test_a_table_without_markers_reads_nothing_as_irrealis() -> None:
    edited = CLAIMS_YAML
    for key in ("modals", "infinitive", "verbs", "conjunctions"):
        start = edited.index(f"    {key}: [")
        end = edited.index("]", start) + 1
        edited = edited[:start] + f"    {key}: []" + edited[end:]
    table = parse_claim_table(edited.encode())
    assert claims_in("must be restored", table) == {"restored"}
    with pytest.raises(ClaimTableError):  # a verb that is no phrase stays refused
        parse_claim_table(edited.replace("verbs: []", "verbs: [finish]").encode())
