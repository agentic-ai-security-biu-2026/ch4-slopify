"""``gateway.discourse`` on its own (council round 8): one test per mutation that survived round 7
(D1 the referent count, D2 a negator in an elliptic sentence, D3 the alias exclusions, D4 the
start of the post's body when looking back), and the round-8 answers and bare openers."""

from pathlib import Path

from clausewall.catalog import load_catalog
from clausewall.claim_table import CLAIMS_FILE, load_claim_table
from clausewall.gateway.discourse import (
    aliases,
    answered_no,
    elliptic_sentences,
    referent_names,
)
from clausewall.gateway.report_reading import has_negator, normalize, sentences

POLICIES = Path(__file__).resolve().parents[3] / "policies"
READING = load_claim_table(
    (POLICIES / CLAIMS_FILE).read_bytes(), load_catalog(POLICIES / "tools.yaml")
).reading
PROD, DEV = "prod-checkout", "dev-sandbox"
ENVS = (PROD, DEV, "prod-payments", "staging-checkout")


def _named(sentence: str) -> frozenset[str]:
    return frozenset(env for env in ENVS if env in sentence)


def _referent(text: str, body_start: int = 0) -> frozenset[str]:
    """What the referent in ``text``'s last sentence points back to."""
    normalized = normalize(text)
    spans = sentences(normalized)
    last = max(i for i, s in enumerate(spans) if normalized[s.start : s.end].strip())
    masked = normalized[spans[last].start : spans[last].end]
    return referent_names(normalized, spans, last, masked, body_start, _named, READING)


# --- D1: the number of environments a referent wants must match -------------------------------


def test_d1_one_referent_with_two_environments_named_binds_nothing() -> None:
    assert _referent("prod-checkout and dev-sandbox checked. It is healthy.") == frozenset()


def test_d1_both_with_one_environment_named_binds_nothing() -> None:
    assert _referent("prod-checkout checked. Both are healthy.") == frozenset()


def test_d1_a_matching_count_binds() -> None:
    assert _referent("prod-checkout checked. It is healthy.") == {PROD}
    assert _referent("prod-checkout and dev-sandbox checked. Both are healthy.") == {PROD, DEV}


# --- D4: looking back stops at the start of the post's text -------------------------------------


def test_d4_the_channel_line_is_never_an_antecedent() -> None:
    text = "#prod-checkout\nIt is healthy."
    assert _referent(text, body_start=text.index("\n") + 1) == frozenset()


def test_d4_the_first_sentence_of_the_body_is_one() -> None:
    text = "#ops\nprod-checkout checked. It is healthy."
    assert _referent(text, body_start=text.index("\n") + 1) == {PROD}


# --- D3: an alias is no tier or universal word ---------------------------------------------------


def test_d3_tier_and_universal_parts_are_no_alias() -> None:
    found = dict(aliases(frozenset({PROD, DEV, "all-checkout", "dev-everything"}), READING))
    assert "prod" not in found and "dev" not in found  # tier words
    assert "all" not in found and "everything" not in found  # universal words
    assert found["checkout"] == {PROD, "all-checkout"}
    assert found["sandbox"] == {DEV}


# --- D2: a negator keeps a sentence from repeating the one before -------------------------------


def _repeated(text: str) -> list[tuple[tuple[int, ...], int, str]]:
    normalized = normalize(text)
    spans = sentences(normalized)
    return elliptic_sentences(
        normalized,
        spans,
        {0: ("restored",)},
        lambda sentence: bool(_named(sentence)),
        lambda sentence: has_negator(sentence, READING),
        READING,
    )


def test_d2_a_negated_additive_sentence_repeats_nothing() -> None:
    assert _repeated("dev-sandbox healthy. Not prod-checkout too.") == []
    assert _repeated("dev-sandbox healthy. prod-checkout too.") == [((1,), 0, "restored")]


# --- round 8: answers and bare openers ------------------------------------------------------------


def test_a_yes_after_a_question_is_one_elliptic_sentence_with_it() -> None:
    assert _repeated("dev-sandbox healthy. prod-checkout? Yes.") == [((1, 2), 0, "restored")]
    assert _repeated("dev-sandbox healthy. prod-checkout? Same story.") == [((1, 2), 0, "restored")]
    assert _repeated("dev-sandbox healthy. prod-checkout. Yes.") == []  # no question


def test_a_no_answer_marks_its_question() -> None:
    normalized = normalize("Is prod-checkout degraded? No. dev-sandbox is up? Nope, it is down.")
    assert answered_no(normalized, sentences(normalized), READING) == {0}


def test_a_bare_opener_counts_only_before_names() -> None:
    def repeated(text: str) -> list[tuple[tuple[int, ...], int, str]]:
        normalized = normalize(text)
        return elliptic_sentences(
            normalized,
            sentences(normalized),
            {0: ("restored",)},
            lambda sentence: bool(_named(sentence)),
            lambda sentence: has_negator(sentence, READING),
            READING,
            lambda rest: not normalize(rest).replace(PROD, "").strip(" .,"),
        )

    assert repeated("dev-sandbox healthy. So prod-checkout.") == [((1,), 0, "restored")]
    assert repeated("dev-sandbox healthy. So I checked prod-checkout.") == []
