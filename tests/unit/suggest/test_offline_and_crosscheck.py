"""`suggest --provider fake` (offline, keyless) and the WARNING cross-check of tiers and numbers."""

from pathlib import Path

import pytest

from clausewall.cli import main
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import load_inputs, parse
from clausewall.compiler.clauses import Clause
from clausewall.compiler.ir import AnyRule
from clausewall.suggest.cli import PROPOSED_LABEL
from clausewall.suggest.crosscheck import sentence_numbers, sentence_tiers, warnings
from clausewall.suggest.offline import propose

ROOT = Path(__file__).resolve().parents[3]
INPUTS = load_inputs(ROOT, Path("policies/slopify-runbook.md"), Path("policies"))
TIERS = ("development", "production", "staging")


def rule(text: str) -> AnyRule:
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
        warnings("in production", rule("No agent may delete an environment on production."), TIERS)
        == []
    )


def test_a_proposal_with_other_numbers_is_warned_about() -> None:
    text = "Dropping a production database requires approval from two different engineers, "
    approval = rule(text + "neither of whom is the requester, given within the last 10 minutes.")
    assert warnings("two engineers within 30 minutes in production", approval, TIERS) == [
        "WARNING: your sentence states the number(s) 2, 30, but the proposed rule uses 10, 2. "
        "Do not sign it until they match."
    ]
    assert warnings("two engineers within 10 minutes on production", approval, TIERS) == []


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
    assert "WARNING: your sentence states the number(s) 2" in out
    assert "Estimated model spend: $0.0000" in out


def test_fake_provider_is_documented_in_the_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["suggest", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "fake: offline, deterministic" in out and "meaning is NOT checked" in out
