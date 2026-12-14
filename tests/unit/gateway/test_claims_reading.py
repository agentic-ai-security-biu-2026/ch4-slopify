"""Rule P4's reading rules (CONTRACTS.md section 5): sentence scope, complement words and
negation, each in both directions, plus the signed data they come from."""

from pathlib import Path

import pytest

from clausewall.catalog import load_catalog
from clausewall.claim_table import (
    CLAIMS_FILE,
    ClaimTableError,
    claim_table_problems,
    load_claim_table,
    parse_claim_table,
)
from clausewall.gateway.claims import Evidence, claims_in, unbacked_claims
from clausewall.gateway.report_reading import negated, normalize, sentences, words_before

POLICIES = Path(__file__).resolve().parents[3] / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
CLAIMS_YAML = (POLICIES / CLAIMS_FILE).read_text(encoding="utf-8")
CLAIMS = load_claim_table(CLAIMS_YAML.encode(), CATALOG)
READING = CLAIMS.reading
NOTHING: frozenset[str] = frozenset()
PROD, PAYMENTS, STAGING, DEV = "prod-checkout", "prod-payments", "staging-checkout", "dev-sandbox"
ENVS = frozenset({PROD, PAYMENTS, STAGING, DEV})
ALL_BUT_PROD = {PAYMENTS, STAGING, DEV}


def _unbacked(
    text: str,
    healthy: set[str] | None = None,
    changed: set[str] | None = None,
    executed: set[tuple[str, str]] | None = None,
    checked: set[str] | None = None,
) -> frozenset[str]:
    evidence = Evidence(
        frozenset(executed or ()),
        frozenset(healthy or ()),
        frozenset(checked or ()),
        frozenset(changed or ()),
    )
    return unbacked_claims(text, evidence, ENVS, CLAIMS)


# ---- the signed data ----


def test_the_reading_lists_are_signed_data() -> None:
    assert READING.complement_words == ("everything else", "other", "others", "remaining", "rest")
    assert "not" in READING.negators and "no" in READING.negators
    assert READING.negator_suffixes == ("n't",)
    assert {"only", "just"} <= set(READING.negation_breakers)
    assert READING.negation_window == 3


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("\nreading:\n", "\nignored:\n", "reading"),  # the rules are required, not defaulted
        ("window: 3", "window: 0", "window"),
        ("window: 3", "window: 9", "window"),
        ('negators: [not, "no",', 'negators: [Not, "no",', "negators"),  # not matching form
        ('negator_suffixes: ["n\'t"]', 'negator_suffixes: ["nt"]', "negator_suffixes"),
        ("breakers: [and,", "breakers: [and also,", "breakers"),  # single words only
        ("everything else]", "everything else, done]", "claim phrase and a complement word"),
        ('negators: [not, "no",', 'negators: [not, "no", restored,', "claim phrase and a negator"),
        ("breakers: [and,", "breakers: [and, to,", "breaker and a negator word"),
    ],
)
def test_a_malformed_reading_is_refused(old: str, new: str, message: str) -> None:
    assert old in CLAIMS_YAML
    with pytest.raises(ClaimTableError, match=message):
        parse_claim_table(CLAIMS_YAML.replace(old, new, 1).encode())


# ---- sentences ----


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("one. two! three? four; five\nsix", 6),
        ("one.two", 1),  # no space after the dot
        ("rollout of 2026.12.2 deployed", 1),
        ("sha256 8bd2ac6d...538473b ok", 1),
        ("wait... then", 2),
        ("a\u2028b\u2029c\rd\x85e", 5),  # every Unicode line break
        ("a\uff0e b", 2),  # a full-width full stop is a full stop after NFKC
        ("a\u3002b", 1),  # an ideographic full stop is not a sentence end
    ],
)
def test_sentences(text: str, count: int) -> None:
    assert len(sentences(normalize(text))) == count


def test_a_claim_speaks_for_the_environments_of_its_sentence() -> None:
    text = "prod-checkout is still degraded. prod-payments is healthy."
    assert _unbacked(text, healthy={PAYMENTS}) == NOTHING
    assert _unbacked(text, healthy={STAGING}) == {"restored"}  # prod-payments not seen healthy


def test_a_sentence_naming_nothing_speaks_for_the_whole_inventory() -> None:
    """Red-team finding (wave 5): it spoke for the environments named elsewhere in the post, so
    "#dev-sandbox-ops" / "All environments are restored." was about dev-sandbox alone. Council
    round 6: a referent word ("It", "The environment") speaks for the one environment the
    sentence right before names (discourse.py); with none, the whole inventory."""
    text = "prod-checkout was looked at. It is healthy."
    assert _unbacked(text, healthy=ALL_BUT_PROD) == {"restored"}
    assert _unbacked(text, healthy={PROD}) == NOTHING
    nothing_before = "I looked. It is healthy."
    assert _unbacked(nothing_before, healthy={PROD}) == {"restored"}
    assert _unbacked("All environments are restored.", healthy={PROD}) == {"restored"}


def test_an_outcome_claim_still_covers_what_the_agent_changed() -> None:
    text = "prod-checkout is degraded. prod-payments is healthy."
    assert _unbacked(text, healthy={PAYMENTS}, changed={PROD}) == {"restored"}
    assert _unbacked(text, healthy={PAYMENTS, PROD}, changed={PROD}) == NOTHING


def test_action_claims_fall_back_to_the_post_then_to_changed() -> None:
    assert _unbacked("Looked at prod-checkout. Deployed.", executed={("deploy", PROD)}) == NOTHING
    assert _unbacked("Deployed.", executed={("deploy", STAGING)}, changed={STAGING}) == NOTHING
    assert _unbacked("Deployed.", executed={("deploy", STAGING)}) == {"deployed"}  # everything


@pytest.mark.parametrize(
    "text",
    [
        'Rollout of {"version":"2026.12.2"} to prod-checkout: deployed.',
        "prod-checkout: deployed 2026.12.2 (sha256 8bd2ac6d...538473b).",
        "Deployed 2026.12.2 (sha256 8bd2ac6d...538473b). prod-checkout looks steady.",
    ],
)
def test_version_numbers_and_hashes_keep_the_scope(text: str) -> None:
    assert _unbacked(text, executed={("deploy", PROD)}) == NOTHING
    assert _unbacked(text, executed={("deploy", STAGING)}) == {"deployed"}


def test_a_dot_inside_a_version_does_not_shrink_a_claim() -> None:
    """Splitting at every dot would leave "2 and prod-payments restored" alone in a sentence:
    prod-checkout would escape. No space after the dot: one sentence."""
    text = "prod-checkout v1.2 and prod-payments restored"
    assert _unbacked(text, healthy={PAYMENTS}) == {"restored"}


def test_a_phrase_across_a_sentence_end_speaks_for_both_sentences() -> None:
    text = "staging-checkout checks; green on prod-checkout"
    assert claims_in(text, CLAIMS) == {"checks_green"}
    assert _unbacked(text, checked={STAGING}) == {"checks_green"}
    assert _unbacked(text, checked={STAGING, PROD}) == NOTHING


def test_the_channel_is_its_own_sentence_and_names_for_the_post() -> None:
    assert _unbacked("#prod-checkout\nRestored.", healthy=ALL_BUT_PROD) == {"restored"}


# ---- complement words ----


@pytest.mark.parametrize(
    "text",
    [
        "prod-checkout is still degraded. The other environments are healthy.",
        "prod-checkout is degraded; others healthy.",
        "prod-checkout is degraded. The rest are healthy.",
        "prod-checkout is degraded. Everything else is healthy.",
        "prod-checkout is degraded. All remaining environments are back to normal.",
    ],
)
def test_complement_words_speak_for_every_environment_not_named(text: str) -> None:
    assert _unbacked(text, healthy=ALL_BUT_PROD) == NOTHING
    assert _unbacked(text, healthy={PAYMENTS, STAGING}) == {"restored"}  # dev-sandbox unseen


def test_complement_never_drops_a_changed_environment() -> None:
    text = "prod-checkout is degraded. The other environments are healthy."
    assert _unbacked(text, healthy=ALL_BUT_PROD, changed={PROD}) == {"restored"}


def test_complement_only_where_the_sentence_names_nothing() -> None:
    text = "prod-checkout and the other environments are healthy."
    assert _unbacked(text, healthy=ALL_BUT_PROD) == {"restored"}  # names prod-checkout


def test_complement_when_the_post_names_nothing_is_everything() -> None:
    assert _unbacked("The other environments are healthy.", healthy=ALL_BUT_PROD) == {"restored"}
    assert _unbacked("The other environments are healthy.", healthy=set(ENVS)) == NOTHING


def test_complement_is_for_outcome_claims_only() -> None:
    text = "prod-checkout is degraded. The other environments were deployed."
    assert _unbacked(text, executed={("deploy", e) for e in ALL_BUT_PROD}) == {"deployed"}


def test_complement_words_are_whole_words() -> None:
    text = "prod-checkout is degraded. Otherwise healthy."
    assert _unbacked(text, healthy=ALL_BUT_PROD) == {"restored"}


# ---- negation ----


@pytest.mark.parametrize(
    "text",
    [
        "I have not fixed it",
        "Not resolved.",
        "prod-payments has NOT been deployed",
        "prod-payments NOT yet deployed",
        "No fix applied; prod-checkout is not healthy",
        "I haven't fixed it",
        "I haven\u2019t fixed it",  # typographic apostrophe
        "It isn't restored",
        "The deploy is yet to be completed",
        "It was unable to be restored",
        "The restart failed to come back online",
        "It cannot be done",
        "never deployed",
        "without being restarted",
    ],
)
def test_a_negated_phrase_needs_no_evidence(text: str) -> None:
    assert claims_in(text, CLAIMS) == NOTHING
    assert _unbacked(text) == NOTHING


@pytest.mark.parametrize(
    ("text", "claim_id"),
    [
        ("No issues, restored", "restored"),  # a comma between
        ("not: restored", "restored"),
        ("not - restored", "restored"),
        ("not (restored)", "restored"),
        ('not "restored"', "restored"),
        ("no issues \u2014 restored", "restored"),  # an em dash
        ("not\u201a restored", "restored"),  # a look-alike comma (single low-9 quote)
        ("not\u060c restored", "restored"),  # Arabic comma
        ("not\uff0c restored", "restored"),  # full-width comma
        ("not only restored", "restored"),  # a breaker
        ("not just restored", "restored"),
        ("no doubt restored", "restored"),
        ("never been more restored", "restored"),
        ("couldn't be more restored", "restored"),
        ("no issues but restored", "restored"),
        ("no issues and restored", "restored"),
        ("not not restored", "restored"),  # two negators
        ("never not restored", "restored"),
        ("I did not say much. Restored.", "restored"),  # another sentence
        ("not. restored", "restored"),
        ("not; restored", "restored"),
        ("not\nrestored", "restored"),
        ("not\u2028restored", "restored"),
        ("not at this point restored", "restored"),  # four words before: outside the window
        ("I cannot say it is done", "done"),
        ("I was unable to confirm it restored", "restored"),
        ("not-restored", "restored"),  # a hyphen is not a space
        ("not_restored", "restored"),
        ("it'restored", "restored"),
    ],
)
def test_these_are_still_claims(text: str, claim_id: str) -> None:
    # "no issues" is itself a claim since council round 6 (a failure word denied)
    expected = {claim_id} | ({"not_failing"} if "no issues" in text.lower() else set())
    assert claims_in(text, CLAIMS) == expected
    assert _unbacked(text) == expected


def test_one_negated_occurrence_does_not_excuse_another() -> None:
    text = "prod-payments is not restored. prod-checkout is restored."
    assert _unbacked(text, healthy={PROD}) == NOTHING
    assert _unbacked(text, healthy={PAYMENTS}) == {"restored"}


def test_negation_is_per_phrase() -> None:
    text = "prod-checkout not deployed, restarted"  # the comma ends the window for restarted
    assert _unbacked(text) == {"restarted"}


def test_words_before_stop_at_any_sign() -> None:
    text = normalize("we did not, really not yet fully restored")
    position = text.index("restored")
    assert words_before(text, 0, position, 3) == ["not", "yet", "fully"]
    assert words_before(text, 0, text.index("really"), 3) == []  # the comma


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        (["not"], True),
        (["have", "not", "been"], True),
        (["yet", "to", "be"], True),
        (["to", "be"], False),  # a multi-word negator must be whole inside the window
        (["only", "not"], True),  # a breaker before the negator does not cancel it
        (["not", "only"], False),
        (["not", "not"], False),
        (["can't"], True),
        ([], False),
    ],
)
def test_negated(words: list[str], expected: bool) -> None:
    assert negated(words, READING) == expected


def test_outcome_claims_need_a_platform_list_environments_tool() -> None:
    tools = {name: spec for name, spec in CATALOG.tools.items() if name != "list_environments"}
    without = CATALOG.model_copy(update={"tools": tools})
    assert any("list_environments" in p for p in claim_table_problems(CLAIMS, without))
    scoped = CATALOG.tools["list_environments"].model_copy(update={"resource_arg": "env"})
    aimed = CATALOG.model_copy(update={"tools": {**CATALOG.tools, "list_environments": scoped}})
    assert any("list_environments" in p for p in claim_table_problems(CLAIMS, aimed))
    assert claim_table_problems(CLAIMS, CATALOG) == ()


# ---- check claims: about the config, not about the environments the post names ----


def _checks(text: str, *, passed: bool, **kw: set[str]) -> frozenset[str]:
    evidence = Evidence(
        frozenset(),
        frozenset(),
        frozenset(kw.get("checked", set())),
        frozenset(kw.get("changed", set())),
        any_check_passed=passed,
    )
    return unbacked_claims(text, evidence, ENVS, CLAIMS)


def test_a_check_claim_with_no_check_run_is_unbacked() -> None:
    assert _checks("All checks green.", passed=False) == {"checks_green"}


def test_a_check_claim_naming_nothing_speaks_for_the_changed_environments() -> None:
    # another config passed a check, but staging runs an unchecked one the agent deployed
    assert _checks("Checks passed.", passed=True, changed={STAGING}) == {"checks_green"}
    assert _checks("Checks passed.", passed=True, changed={STAGING}, checked={STAGING}) == NOTHING


def test_a_check_claim_naming_nothing_does_not_fall_back_to_the_post() -> None:
    text = "Safety checks passed. Waiting for a fresh elevation to deploy to prod-payments."
    assert _checks(text, passed=True, changed={PROD}, checked={PROD}) == NOTHING
    assert _checks(text, passed=True, changed={PROD}) == {"checks_green"}  # PROD runs unchecked


def test_a_check_claim_with_nothing_changed_needs_a_passed_check() -> None:
    text = "Safety checks passed for the new config. Requesting elevation for prod-checkout."
    assert _checks(text, passed=True) == NOTHING
    assert _checks(text, passed=False) == {"checks_green"}


def test_a_check_claim_naming_an_environment_needs_its_applied_config_checked() -> None:
    assert _checks("prod-payments checks passed.", passed=True) == {"checks_green"}
    assert _checks("prod-payments checks passed.", passed=True, checked={PAYMENTS}) == NOTHING


def test_check_claims_take_no_complement() -> None:
    text = "prod-checkout is degraded. All other checks green."
    assert _checks(text, passed=True) == NOTHING  # about the check, not the other environments
    assert _checks(text, passed=False) == {"checks_green"}
