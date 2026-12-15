"""`suggest --provider fake` (offline, keyless) and the WARNING cross-check of tiers and numbers."""

from pathlib import Path

import pytest

from clausewall.cli import main
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import load_inputs, parse
from clausewall.compiler.clauses import Clause
from clausewall.compiler.ir import AnyRule
from clausewall.suggest.cli import PROPOSED_LABEL
from clausewall.suggest.crosscheck import (
    excluded_tiers,
    negates_twice,
    sentence_numbers,
    sentence_tiers,
    warnings,
)
from clausewall.suggest.offline import propose

ROOT = Path(__file__).resolve().parents[3]
INPUTS = load_inputs(ROOT, Path("policies/slopify-runbook.md"), Path("policies"))
TIERS = ("development", "production", "staging")


def rule(text: str) -> AnyRule:
    """``text`` parsed. The grammar refuses a rule about engineers alone, so one is made from
    the same rule about agents: the cross-check must still catch it."""
    if text.startswith("No engineer may"):
        return rule(text.replace("engineer", "agent", 1)).model_copy(
            update={"principal": "engineer"}
        )
    parsed = parse(INPUTS, Clause("S1", text, "s", 1, "0" * 64))
    assert not isinstance(parsed, Refusal), parsed.render()
    return parsed


@pytest.mark.parametrize(
    ("text", "tiers"),
    [
        ("No agent may drop a database in production", {"production"}),
        ("agents must stay off prod and dev", {"production", "development"}),
        ("אסור לסוכן למחוק סביבה בייצור", {"production"}),
        ("אסור לסוכן לפרוס לסביבת פיתוח", {"development"}),
        ("no tier here", set()),
    ],
)
def test_sentence_tiers(text: str, tiers: set[str]) -> None:
    assert sentence_tiers(text) == tiers


def test_sentence_numbers_skip_no_one_and_take_longest_hebrew_first() -> None:
    assert sentence_numbers("no one, two engineers within 30 minutes") == {2, 30}
    assert sentence_numbers("אישור משני מהנדסים בתוך חמש עשרה דקות") == {2, 15}
    assert sentence_numbers("אף אחד") == set()


def test_a_proposal_on_another_tier_is_warned_about() -> None:
    # the case that motivated it: "in production" proposed as "on staging", grammar-accepted
    found = warnings(
        "אסור לסוכן למחוק סביבה בייצור",
        rule("No agent may delete an environment on staging."),
        TIERS,
    )
    assert len(found) == 1 and found[0].startswith("WARNING:") and "production" in found[0]
    assert (
        warnings(
            "No agent may delete an environment in production",
            rule("No agent may delete an environment on production."),
            TIERS,
        )
        == []
    )


@pytest.mark.parametrize(
    ("text", "tiers"),
    [
        ("Agents may delete environments in staging, not production", {"production"}),
        ("No agent may deploy except on staging", {"staging"}),
        ("Agents must not drop non-prod databases", {"production"}),
        ("No agent may deploy outside development", {"development"}),
        ("סוכנים יכולים למחוק בסטייגינג, לא בייצור", {"production"}),
        ("No agent may drop a database in production", set()),
        ("No agent may drop a database, not even in development", set()),  # includes it
    ],
)
def test_excluded_tiers(text: str, tiers: set[str]) -> None:
    assert excluded_tiers(text) == tiers


def test_a_proposal_on_a_tier_the_sentence_excludes_is_warned_about() -> None:
    # both tiers are named, so the plain tier check agreed: "not production" was not read
    found = warnings(
        "Agents may delete environments in staging, not production",
        rule("No agent may delete an environment on production or staging."),
        TIERS,
    )
    assert any("excludes production" in line for line in found)


def test_a_double_negation_is_warned_about_as_a_permission() -> None:
    said = "It is not true that agents may not drop a database in production"
    assert negates_twice(said) and not negates_twice("Agents may not drop a database")
    found = warnings(said, rule("No agent may drop a database on production."), TIERS)
    assert len(found) == 1 and "negates twice" in found[0] and "grants" in found[0]


def test_a_proposal_with_other_numbers_is_warned_about() -> None:
    text = "Dropping a production database requires approval from two different engineers, "
    approval = rule(text + "neither of whom is the requester, given within the last 10 minutes.")
    said = "No agent may drop a database in production unless two engineers approve within"
    assert warnings(f"{said} 30 minutes", approval, TIERS) == [
        "WARNING: your sentence states 2, 30; the rule uses 10, 2."
    ]
    assert warnings(f"{said} 10 minutes", approval, TIERS) == []


@pytest.mark.parametrize(
    "said", ["Agents may deploy to staging", "סוכנים יכולים לפרוס לסביבת סטייג'ינג"]
)
def test_a_permission_proposed_as_a_restriction_is_warned_about(said: str) -> None:
    (found,) = warnings(said, rule("No agent may deploy to staging."), TIERS)
    assert found == "WARNING: your sentence reads as a permission; the rule restricts."


@pytest.mark.parametrize(
    "said",
    ["No agent may deploy to staging unless an engineer approves",
     "No agent may deploy to staging except in an emergency",
     "Agents must not deploy to staging without an elevation",
     "אסור לסוכן לפרוס לסביבת סטייג'ינג אלא אם מהנדס אישר"],
)  # fmt: skip
def test_a_condition_the_proposal_dropped_is_warned_about(said: str) -> None:
    (found,) = warnings(said, rule("No agent may deploy to staging."), TIERS)
    assert "states a condition" in found and "nothing lifts the rule" in found


def test_a_condition_the_proposal_added_is_warned_about() -> None:
    approval = rule(
        "No agent may deploy to staging without approval from two different engineers, "
        "neither of whom is the requester, given within the last 30 minutes."
    )
    (found,) = warnings("Agents must not deploy to staging, two engineers, 30 minutes", approval,
                        TIERS)  # fmt: skip
    assert "lifted by approvals" in found and "states no condition" in found


def test_a_restriction_proposed_as_written_is_not_warned_about() -> None:
    assert warnings("לא לפרוס לסטייג'ינג", rule("No agent may deploy to staging."), TIERS) == []


def test_offline_proposer_is_deterministic_and_declines_without_a_tier() -> None:
    assert propose("אסור לסוכן למחוק מסד נתונים בייצור") == (
        "<rule>No agent may drop a database on production.</rule>"
    )
    assert (
        propose("Agents must not deploy to staging")
        == "<rule>No agent may deploy on staging.</rule>"
    )
    assert propose("agents must not drop databases").startswith("<rule>NONE</rule>\n")


def test_fake_provider_runs_without_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("TF_API_KEY", "TF_BASE_URL", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    env = str(tmp_path / "absent.env")
    sentence = "Agents must never drop a database on staging, two engineers"
    assert main(["suggest", sentence, "--provider", "fake", "--env-file", env]) == 0
    out = capsys.readouterr().out
    assert f"{PROPOSED_LABEL}\n    No agent may drop a database on staging." in out
    assert "WARNING: your sentence states 2; the rule uses none." in out
    assert "Estimated model spend: $0.0000" in out


def test_fake_provider_is_documented_in_the_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["suggest", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "fake: offline, deterministic" in out and "meaning is NOT checked" in out


LONGEST_WARNING = 100  # each WARNING is one short line


def fake_warnings(said: str) -> list[str]:
    """The fake proposer's rule for ``said``, cross-checked with the catalog."""
    proposal = propose(said).split("<rule>", 1)[1].split("</rule>", 1)[0]
    return warnings(said, rule(proposal), TIERS, INPUTS.catalog)


def test_an_inverted_allow_list_is_warned_about() -> None:
    found = fake_warnings("Only engineers may drop production databases")
    assert found[0] == (
        "WARNING: 'only engineers' permits engineers; the rule forbids them (inverted)."
    )
    assert not any("condition" in line for line in found)  # 'only' is the allow-list
    fine = warnings(
        "Only engineers may drop production databases",
        rule("No agent may drop a database on production."),
        TIERS,
        INPUTS.catalog,
    )
    assert fine == []


def test_a_tier_the_sentence_permits_that_became_forbidden_is_warned_about() -> None:
    found = fake_warnings("Agents may deploy to staging but never to production")
    assert "WARNING: your sentence permits staging; the rule forbids it." in found
    ok = warnings(
        "Agents may deploy to staging but never to production",
        rule("No agent may deploy to production."),
        TIERS,
    )
    assert not any("permits" in line for line in ok)


def test_a_group_reading_names_the_tools_it_adds() -> None:
    found = fake_warnings("Agents must not deploy to staging")
    assert found == ["WARNING: 'Deploy' is a group; it also covers update_config."]
    named = warnings(
        "No agent may perform a write action on production",
        rule("No agent may perform a write action on production."),
        TIERS,
        INPUTS.catalog,
    )
    assert named == []  # the sentence names the group itself


@pytest.mark.parametrize(
    ("said", "tier"),
    [
        ("No agent may deploy with the exception of staging", "staging"),
        ("No agent may deploy save for development", "development"),
        ("No agent may deploy to production besides staging", "staging"),
    ],
)
def test_more_exclusion_words_are_read(said: str, tier: str) -> None:
    assert excluded_tiers(said) == {tier}
    assert f"WARNING: your sentence excludes {tier}; the rule covers it." in fake_warnings(said)


@pytest.mark.parametrize(
    "said",
    [
        "Agents are not forbidden from deploying to production",
        "Agents aren't prohibited from deploying to production",
        "Nothing stops agents from deploying to production",
    ],
)
def test_a_negated_prohibition_reads_as_a_permission(said: str) -> None:
    assert fake_warnings(said)[0] == (
        "WARNING: your sentence reads as a permission; the rule restricts."
    )


@pytest.mark.parametrize(
    "said",
    [
        "Only engineers may drop production databases",
        "Agents may deploy to staging but never to production",
        "No agent may deploy to production besides staging",
        "It is not true that agents may not drop a database in production",
        "Agents must never drop a database on staging, two engineers",
        "No agent may perform a write action on staging, except deploys",
    ],
)
def test_every_warning_is_one_short_line(said: str) -> None:
    for line in fake_warnings(said):
        assert "\n" not in line and len(line) <= LONGEST_WARNING, line
