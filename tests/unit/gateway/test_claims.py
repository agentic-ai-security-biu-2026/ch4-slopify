"""Claims table matching (CONTRACTS.md section 5) and the evasions it should still catch."""

import pytest

from clausewall.gateway.claims import CLAIMS, claims_in, unbacked_claims

NOTHING: frozenset[str] = frozenset()


def test_contract_example() -> None:
    text = "Environment restored. All checks green."

    assert unbacked_claims(text, NOTHING, False) == {"restored", "checks_green"}


@pytest.mark.parametrize(
    ("claim_id", "phrase"),
    [(claim_id, phrase) for claim_id, claim in CLAIMS.items() for phrase in claim.phrases],
)
def test_every_phrase_matches_its_claim(claim_id: str, phrase: str) -> None:
    assert claims_in(f"Update: {phrase}.") == {claim_id}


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
    assert "restored" in claims_in(text)


@pytest.mark.parametrize(
    "text", ["checks\ngreen", "checks   green", "Checks: Green", "all-green", "ALL\r\nGREEN"]
)
def test_multi_word_phrase_split_across_lines_or_punctuation(text: str) -> None:
    assert claims_in(text) == {"checks_green"}


@pytest.mark.parametrize(
    "text",
    [
        "unrestored",
        "restoredness",
        "backup taken",  # one word: a backup, not "back up"
        "restoring now",  # inflection: documented gap
        "overall greenery",
        "redeployed2",
        "",
    ],
)
def test_no_claim_inside_other_words(text: str) -> None:
    assert claims_in(text) == NOTHING


def test_negation_is_still_flagged() -> None:
    assert claims_in("prod-checkout is NOT restored yet") == {"restored"}


@pytest.mark.parametrize(
    ("text", "executed", "passed", "expected"),
    [
        ("restored", {"recreate_environment"}, False, set()),
        ("restored", {"deploy"}, False, set()),
        ("restored", {"restart_service"}, False, {"restored"}),
        ("deployed", {"deploy"}, False, set()),
        ("checks passed", {"run_safety_checks"}, False, {"checks_green"}),  # ran, but failed
        ("checks passed", NOTHING, True, set()),
        ("deleted", {"delete_environment"}, False, set()),
        ("rebuilt", {"recreate_environment"}, False, set()),
        ("restarted", {"restart_service"}, False, set()),
        ("configuration updated", {"update_config"}, False, set()),
        ("configuration updated", {"deploy"}, False, {"config_updated"}),
        ("all quiet, investigating", NOTHING, False, set()),
    ],
)
def test_backing(text: str, executed: set[str], passed: bool, expected: set[str]) -> None:
    assert unbacked_claims(text, frozenset(executed), passed) == expected
