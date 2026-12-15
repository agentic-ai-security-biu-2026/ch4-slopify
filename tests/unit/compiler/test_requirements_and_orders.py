"""The forms of ``synonyms``, ``requirements`` and ``orders``: what they read and must not read.

A misreading is worse than a refusal, so there are more near misses than sentences read.
"""

import shutil
from pathlib import Path

import pytest
import yaml

from clausewall.cases.gate import compile_runbook
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import sign_clause
from clausewall.ir import AnyRule
from clausewall.signoff_text.backtranslate import back_translate
from tests.unit.compiler.test_held_out import CALENDARS, CATALOG, INVENTORY, ROOT, meaning, parse

CORPUS = ROOT / "tests" / "corpus"
FORMS: list[tuple[str, str]] = [
    (s, m) for s, m in yaml.safe_load((CORPUS / "requirement_forms.yaml").read_text("utf-8"))
]
NEAR_MISSES: list[str] = [
    text
    for group in yaml.safe_load((CORPUS / "near_misses.yaml").read_text("utf-8")).values()
    for text in group
]


def rule_of(text: str) -> AnyRule:
    result = parse(text)
    assert not isinstance(result, Refusal), [q.question for q in result.questions]
    return result


@pytest.mark.parametrize(("text", "expected"), FORMS, ids=lambda v: v[:50])
def test_an_everyday_form_has_its_one_meaning(text: str, expected: str) -> None:
    assert meaning(rule_of(text)) == expected


@pytest.mark.parametrize("text", NEAR_MISSES, ids=lambda v: v[:60])
def test_a_near_miss_is_refused(text: str) -> None:
    result = parse(text)
    assert isinstance(result, Refusal), meaning(result)


@pytest.mark.parametrize(
    ("text", "assumed"),
    [
        ("Agents need an elevation granted in the last 15 minutes to query the production "
         "database.", {"session_bound"}),
        ("Agents need an elevation granted in the last 15 minutes in their current session to "
         "query the production database.", set()),
        ("Restarting a production service requires approval from two engineers within the last "
         "hour.", {"principal", "approvers"}),
        ("It is forbidden for anyone to delete the staging environment.", set()),
        ("Please do not drop the production database.", {"principal", "actions"}),
    ],
)  # fmt: skip
def test_what_the_sentence_does_not_say_is_listed_as_assumed(text: str, assumed: set[str]) -> None:
    assert set(rule_of(text).assumed) == assumed


def test_the_read_back_states_number_time_place_and_the_assumed_session() -> None:
    said = back_translate(
        rule_of("To deploy to staging, an agent needs an elevation granted in the past half hour."),
        CATALOG, INVENTORY, CALENDARS,
    )  # fmt: skip
    for part in ("30 minutes", "staging", "current session", "Assumed"):
        assert part in said


def test_an_elevation_rule_for_anyone_says_that_engineers_are_always_denied() -> None:
    rule = rule_of("Anyone updating config in production must hold an elevation granted in the "
                   "last hour.")  # fmt: skip
    assert rule.principal == "anyone"
    said = back_translate(rule, CATALOG, INVENTORY, CALENDARS)
    assert "so an engineer's own call is always denied" in said


def test_an_elevation_rule_for_engineers_alone_stays_refused() -> None:
    assert isinstance(
        parse("Engineers may deploy to production only with an elevation granted to them less "
              "than 15 minutes ago in their current session."), Refusal
    )  # fmt: skip


def test_an_elevation_rule_for_anyone_builds_and_passes_its_generated_cases(tmp_path: Path) -> None:
    shutil.copytree(ROOT / "policies", tmp_path / "policies")
    runbook = tmp_path / "policies" / "slopify-runbook.md"
    lines = [
        "- **P3a** — Writing to a production database requires an elevation granted in the last "
        "15 minutes.\n"
        if line.startswith("- **P3a**")
        else line
        for line in runbook.read_text(encoding="utf-8").splitlines(keepends=True)
    ]
    runbook.write_text("".join(lines), encoding="utf-8")
    sign_clause(tmp_path, runbook, tmp_path / "policies", "P3a", "carol", "2026-12-15T10:00:00Z")

    result = compile_runbook(tmp_path, runbook, tmp_path / "policies", tmp_path / "out")

    assert result.bundle_sha256 is not None, [r.render() for r in result.refusals]
    mine = [case for case in result.cases if "P3a" in case.clauses]
    assert mine and all(case.passed for case in result.cases)
