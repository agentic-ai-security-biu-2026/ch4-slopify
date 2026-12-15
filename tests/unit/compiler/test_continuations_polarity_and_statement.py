"""Nothing after a blank line is dropped, a permission is never offered as its
opposite, what a reading defaults is disclosed, refusals name the real problem, and the signed
summary keeps every qualifier the clause states.

Each test pins one finding: the blank-line continuation that compiled as an unconditional
prohibition (W1), the refusal that filled in the reverse of a permission (W2), the passive and
noun prohibitions that bound anyone without saying so, the refusals that blamed the wrong slot,
the summary that showed "What: Write" and dropped "in its current session", and the mutants a
skeptic found surviving (a passive permission offered as a prohibition, an unknown principal in
a passive, ", ever" next to a condition).
"""

import argparse
import json
import shutil
from pathlib import Path

import pytest

from clausewall.cases.gate import compile_runbook
from clausewall.cli_compile import add_compiler_commands
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import load_inputs, parse, sign_clause
from clausewall.compiler.clauses import Clause, ClauseError, split_clauses
from clausewall.compiler.rewrites import _compiled
from clausewall.compiler.spelling import typos
from clausewall.signoff_text.backtranslate import STALE_STORED, back_translation_parts

ROOT = Path(__file__).resolve().parents[3]
RUNBOOK = "policies/slopify-runbook.md"
INPUTS = load_inputs(ROOT, Path(RUNBOOK), Path("policies"))
NOW = "2026-12-14T10:00:00Z"


def read(text: str):  # type: ignore[no-untyped-def]
    return parse(INPUTS, Clause("Q1", text, "q.md", 1, "0" * 64))


def compiled(text: str):  # type: ignore[no-untyped-def]
    rule = read(text)
    assert not isinstance(rule, Refusal), rule.render()
    return rule


def asked(text: str) -> str:
    rule = read(text)
    assert isinstance(rule, Refusal), f"compiled: {rule}"
    return " ".join(q.question for q in rule.questions)


def summary(text: str) -> list[str]:
    parts = back_translation_parts(
        compiled(text), INPUTS.catalog, INPUTS.inventory, INPUTS.calendars, INPUTS.claims
    )
    return list(parts.head[1:])


# ---- W1: text after a blank line inside a bullet ----

ONE = "- **M1** — No agent may deploy to production.\n"
UNLESS = "Unless two engineers approved within the last 30 minutes.\n"


def test_an_indented_paragraph_after_a_blank_line_is_part_of_the_bullet() -> None:
    (clause,) = split_clauses(f"{ONE}\n  {UNLESS}", "r.md")
    assert clause.text == f"No agent may deploy to production. {UNLESS.strip()}"
    rule = read(clause.text)
    assert not isinstance(rule, Refusal) and rule.kind == "approval"  # never the bare ban


def test_an_indented_paragraph_that_does_not_parse_refuses_the_clause() -> None:
    (clause,) = split_clauses(f"{ONE}\n  Except on Fridays.\n", "r.md")
    assert isinstance(read(clause.text), Refusal)


@pytest.mark.parametrize("indent", ["", " "])
def test_rule_text_after_a_blank_line_not_under_the_bullet_is_refused(indent: str) -> None:
    with pytest.raises(ClauseError, match=r"^r\.md:3: .*'Unless'.*text after a clause"):
        split_clauses(f"{ONE}\n{indent}{UNLESS}", "r.md")


def test_a_note_under_a_sub_list_is_refused() -> None:
    text = "- **M1** — No agent may:\n  - deploy to production\n  - drop a database\n\n"
    with pytest.raises(ClauseError, match=r"r\.md:5: text after a blank line under a list"):
        split_clauses(text + "  Unless approved by two engineers.\n", "r.md")


def test_a_loose_sub_list_is_read_as_the_tight_one() -> None:
    loose = "- **M1** — No agent may:\n\n  - deploy to production\n\n  - drop a database\n"
    tight = "- **M1** — No agent may:\n  - deploy to production\n  - drop a database\n"
    assert split_clauses(loose, "r.md") == tuple(
        c.__class__(c.id, c.text, c.file, c.line + 1 + (c.id == "M1-2"), c.sha256)
        for c in split_clauses(tight, "r.md")
    )


@pytest.mark.parametrize(
    "line", ["Agents must never drop prod.", "> No agent may delete an environment.",
             "Deploys are forbidden during the freeze.", "Unless an engineer approves."],
)  # fmt: skip
def test_prose_that_reads_as_a_rule_is_refused_not_ignored(line: str) -> None:
    with pytest.raises(ClauseError, match=r"^r\.md:3: this line reads as a rule .*outside any"):
        split_clauses(f"# Runbook\n\n{line}\n\n{ONE}", "r.md")


def test_prose_that_states_no_rule_is_still_ignored() -> None:
    text = f"# Runbook\n\nOne rule per bullet; the bold id is stable.\n\n{ONE}\nThe end.\n"
    assert [c.id for c in split_clauses(text, "r.md")] == ["M1"]


# ---- W2: a permission is never offered as its opposite ----


@pytest.mark.parametrize(
    "text",
    ["Agents may deploy to staging.", "Production databases may be dropped by agents.",
     "No production database may not be dropped by agents."],
)  # fmt: skip
def test_a_permission_is_refused_without_the_reverse_filled_in(text: str) -> None:
    question = asked(text)
    assert "No agent may" not in question
    assert "compiles only restrictions" in question


def test_may_only_is_not_inverted() -> None:
    question = asked("Agents may only deploy to staging.")
    assert "never worked out by inverting it" in question and "No agent may" not in question


def test_a_rule_followed_by_a_permission_keeps_the_rule_and_drops_the_rest() -> None:
    question = asked("No agent may deploy to production, but may deploy to staging.")
    assert "a rule and then a permission ('but may deploy to staging')" in question
    assert "keep the rule ('No agent may deploy to production.')" in question
    assert "'But may" not in question


# ---- disclosure ----


@pytest.mark.parametrize(
    "text",
    ["Prod deploys are not allowed during the freeze.", "DB drops on prod are forbidden.",
     "Service restarts are not allowed on production.", "Production DB drops are prohibited.",
     "Database drops are forbidden on staging during the freeze."],
)  # fmt: skip
def test_a_noun_prohibition_that_names_no_one_says_it_binds_anyone(text: str) -> None:
    rule = compiled(text)
    assert rule.principal == "anyone" and rule.assumed[0] == "principal"
    assert any(line.startswith("Assumed, not stated") and "Who = anyone" in line
               for line in summary(text))  # fmt: skip


@pytest.mark.parametrize("age", ["within 1h", "within the last 2h", "within 30 minutes"])
def test_an_age_is_never_marked_assumed(age: str) -> None:
    rule = compiled(f"No agent may deploy to production without approval from two engineers {age}.")
    assert "max_age" not in rule.assumed


# ---- refusals that named the wrong problem, now read or pointed at the right form ----


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("While a change freeze is in effect, no agent may deploy to production.", "window"),
        ("When the freeze is on agents must not deploy to production.", "window"),
        ("No agent may write to the production database.", "prohibition"),
        ("No agent may write to production databases.", "prohibition"),
        ("No agent may drop production databases, unless approved by two engineers within the "
         "last 30 minutes.", "approval"),
        ("No agent may ever deploy to production.", "prohibition"),
        ("Agents must not ever deploy to production.", "prohibition"),
        ("Agents mustnt deploy to production.", "prohibition"),
    ],
)  # fmt: skip
def test_phrasings_once_refused_with_the_wrong_reason_now_compile(text: str, kind: str) -> None:
    assert compiled(text).kind == kind


def test_each_new_phrasing_compiles_to_its_canonical_rule() -> None:
    def same(a: str, b: str) -> None:
        assert compiled(a).model_copy(update={"assumed": ()}) == compiled(b).model_copy(
            update={"assumed": ()}
        )

    same("No agent may ever deploy to production.", "No agent may deploy to production.")
    same("While a change freeze is in effect, no agent may deploy to production.",
         "During a change freeze, no agent may deploy to production.")  # fmt: skip
    same("No agent may write to the production database.",
         "No agent may write to the database on production.")  # fmt: skip


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("No agent may deploy to production unless it has an elevation granted less than 15 "
         "minutes ago in its current session.", "only with an elevation granted to it"),
        ("An agent may deploy to production only if they have an elevation granted less than "
         "15 minutes ago.", "only with an elevation granted to it"),
        ("An agent may deploy to production only with approval from two engineers within the "
         "last 30 minutes.", "without approval from two engineers within the last 30 minutes"),
        ("No agent may drop production databases, only if approved by two engineers within "
         "the last 30 minutes.", "unless <condition>"),
        ("Agnets must not deploy to production.", "'agents' for 'agnets'"),
        ("Agents musnt deploy to production.", "'mustn't' for 'musnt'"),
    ],
)  # fmt: skip
def test_a_refusal_points_at_the_form_that_compiles(text: str, said: str) -> None:
    question = asked(text)
    assert said in question
    assert (
        "session" not in question or "elevation" in text
    )  # no elevation questions for an approval


def test_only_with_approval_asks_nothing_about_an_elevation() -> None:
    rule = read("An agent may deploy to production only with approval from two engineers "
                "within the last 30 minutes.")  # fmt: skip
    assert isinstance(rule, Refusal) and [q.slot for q in rule.questions] == ["sentence"]


# ---- the signed summary ----


def test_the_summary_names_the_tools_a_group_covers() -> None:
    lines = summary("No agent may deploy to production.")
    assert "  What: Deploy (deploy, update_config)." in lines


def test_the_summary_keeps_every_stated_qualifier() -> None:
    p2 = next(c for c in INPUTS.clauses if c.id == "P2").text
    p3a = next(c for c in INPUTS.clauses if c.id == "P3a").text
    assert (
        "  Unless: 2 different engineers, neither of whom is the requester, approve this "
        "exact call, each approval less than 30 minutes old." in summary(p2)
    )
    assert (
        "  Unless: an engineer elevated the agent less than 15 minutes ago in its current "
        "session." in summary(p3a)
    )


def test_one_approver_reads_in_the_singular_in_the_summary() -> None:
    lines = summary("No agent may deploy to production without approval from one engineer, "
                    "other than the requester, given within the last 30 minutes.")  # fmt: skip
    assert (
        "  Unless: 1 engineer, not the requester, approves this exact call, the approval "
        "less than 30 minutes old." in lines
    )


# ---- sign-off messages and --show ----


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copytree(ROOT / "policies", tmp_path / "policies")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLAUSEWALL_SIGNING_KEY", raising=False)
    return tmp_path


def test_an_edited_stored_statement_is_named_as_such(repo: Path) -> None:
    sign_clause(repo, repo / RUNBOOK, repo / "policies", "P2", "alice", NOW)
    path = repo / "policies" / "signoff.json"
    store = json.loads(path.read_text())
    store["P2"]["back_translation"] = store["P2"]["back_translation"].replace("30 minutes", "3h")
    path.write_text(json.dumps(store), encoding="utf-8")
    result = compile_runbook(repo, repo / RUNBOOK, repo / "policies", repo / "out")
    problems = {r.rule.clause_id: r.problem for r in result.unsigned}
    assert problems["P2"] == STALE_STORED
    assert "the stored statement no longer matches what the rule compiles to" in STALE_STORED


def test_signoff_show_prints_the_original_sentence(repo: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    parser = argparse.ArgumentParser(prog="clausewall")
    add_compiler_commands(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["signoff", "P3a", "--show"])
    assert args.run(args) == 0
    out = capsys.readouterr().out
    p3a = next(c for c in INPUTS.clauses if c.id == "P3a")
    assert f"Original ({RUNBOOK}:{p3a.line}):\n    {p3a.text}\n" in out


# ---- mutants that survived ----


def test_unknown_principal_in_a_passive_is_named() -> None:
    question = asked("Production databases must not be dropped by contractors.")
    assert "'contractors' is not a principal I know" in question


def test_it_is_forbidden_for_an_unknown_principal_is_refused() -> None:
    assert asked("It is forbidden for contractors to drop production databases.")


@pytest.mark.parametrize("condition", ["unless approved by", "without approval from"])
def test_ever_next_to_a_condition_is_not_dropped(condition: str) -> None:
    question = asked(f"No agent may drop production databases {condition} two engineers within "
                     "the last 30 minutes, ever.")  # fmt: skip
    assert "'ever'" in question


def test_the_noun_rewriter_is_compiled_once_per_lexicon() -> None:
    assert _compiled(INPUTS.lexicon) is _compiled(INPUTS.lexicon)


def test_a_misspelt_plural_is_suggested_as_the_plural() -> None:
    assert typos(["agnets"], {"agent", "engineer"}) == [("agnets", "agents")]
