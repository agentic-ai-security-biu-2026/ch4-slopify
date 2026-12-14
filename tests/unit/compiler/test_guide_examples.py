"""The organisers' examples (examples/guide-policies): the README's table and refusal texts are
the compiler's real output, the signed set compiles to the committed bundle, and the generated
cases of its prohibition have teeth."""

import json
import re
import shutil
from pathlib import Path

import pytest

from clausewall.bundle import MANIFEST, POLICIES, load_bundle, seal_bundle
from clausewall.canonical import sha256_json
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import (
    CASES_NAME,
    BuildResult,
    compile_runbook,
    evidence_dir,
    load_inputs,
    parse,
)
from clausewall.compiler.cases import cases_from_json, render_results, run_cases

ROOT = Path(__file__).resolve().parents[3]
SET = ROOT / "examples" / "guide-policies"
BUNDLE = SET / "bundle"
README = (SET / "README.md").read_text(encoding="utf-8")
ROW = re.compile(r"^\| (G\d+) \| (.*?) \| (refused|reworded|added) \| (.*?) \|$", re.MULTILINE)
TABLE = {m[1]: (m[2], m[3], m[4]) for m in ROW.finditer(README)}
ORIGINALS = load_inputs(ROOT, SET / "originals.md", SET)
RUNBOOK = load_inputs(ROOT, SET / "runbook.md", SET)


def files(directory: Path) -> dict[str, bytes]:
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }


def unticked(text: str) -> str:
    return text.replace("`", "")


def build(root: Path, runbook: str = "runbook.md", out: str = "out") -> BuildResult:
    directory = root / "examples" / "guide-policies"
    return compile_runbook(root, directory / runbook, directory, root / out)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    shutil.copytree(SET, tmp_path / "examples" / "guide-policies")
    return tmp_path


def test_the_table_lists_all_eight_originals_and_the_added_rule() -> None:
    assert sorted(TABLE) == [f"G{i}" for i in range(1, 10)]
    for clause in ORIGINALS.clauses:
        assert unticked(TABLE[clause.id][0]) == unticked(clause.text), clause.id
    assert TABLE["G9"][1] == "added"


@pytest.mark.parametrize("clause", ORIGINALS.clauses, ids=lambda c: c.id)
def test_every_original_is_refused_with_the_questions_the_readme_shows(clause) -> None:
    result = parse(ORIGINALS, clause)
    assert isinstance(result, Refusal), f"{clause.id} compiles: the README is out of date"
    for question in result.questions:
        assert f"[{question.slot}] {question.question}" in README, clause.id


@pytest.mark.parametrize("clause", RUNBOOK.clauses, ids=lambda c: c.id)
def test_every_compiled_rule_is_in_the_table_with_its_exact_wording(clause) -> None:
    _original, outcome, wording = TABLE[clause.id]
    assert outcome in {"reworded", "added"}
    assert wording == clause.text
    assert not isinstance(parse(RUNBOOK, clause), Refusal)


def test_the_refused_rows_are_exactly_those_without_a_compiled_rule() -> None:
    compiled = {c.id for c in RUNBOOK.clauses}
    refused = {cid for cid, (_, outcome, _) in TABLE.items() if outcome == "refused"}
    assert refused == set(TABLE) - compiled == {"G1", "G3", "G4", "G7", "G8"}


def test_kinds() -> None:
    kinds = {c.id: parse(RUNBOOK, c).kind for c in RUNBOOK.clauses}
    assert kinds == {"G2": "approval", "G5": "elevation", "G6": "approval", "G9": "prohibition"}


def test_originals_build_nothing(repo: Path) -> None:
    result = build(repo, "originals.md")
    assert result.bundle_sha256 is None
    assert [r.clause_id for r in result.refusals] == [f"G{i}" for i in range(1, 9)]


def test_committed_guide_bundle_equals_a_fresh_build_and_warns_about_the_overlap(
    repo: Path,
) -> None:
    result = build(repo)

    assert result.bundle_sha256 is not None, [r.render() for r in result.refusals]
    assert all(r.passed for r in result.cases)
    assert [(w.code, w.message.split(" (")[0]) for w in result.warnings] == [
        ("overlapping_rule", "G9 always denies some calls that G6 holds for approval")
    ]
    assert files(BUNDLE) == files(repo / "out"), "rebuild: see examples/guide-policies/README.md"
    assert files(evidence_dir(BUNDLE)) == files(evidence_dir(repo / "out"))
    manifest = json.loads((BUNDLE / MANIFEST).read_text(encoding="utf-8"))
    assert {r["signoff"]["signed_by"] for r in manifest["rules"].values()} == {"carol"}
    assert "examples/guide-policies/vocabulary.yaml" in manifest["sources"]


def test_a_prohibition_covering_every_approval_call_blocks_the_build(repo: Path) -> None:
    runbook = repo / "examples" / "guide-policies" / "runbook.md"
    text = runbook.read_text(encoding="utf-8")
    runbook.write_text(
        text.replace(
            "No agent may delete customer records.",
            "No one may send mail or write customer records.",
        ),
        encoding="utf-8",
    )
    result = build(repo)
    assert [p.code for p in result.problems] == ["unreachable_rule"]
    assert "G9 always denies every call G6 holds for approval" in result.problems[0].message


# ---- the prohibition's generated cases have teeth ----

CASES = cases_from_json((evidence_dir(BUNDLE) / CASES_NAME).read_text(encoding="utf-8"))
MUTATIONS = {  # name: (old text in G9's policy, new text); new None = delete the policy
    "G9 deleted": ("", None),
    "G9 widened to every customer write": ('"delete_customer"', '"CustomerWrite"'),
    "G9 widened to everyone": ("principal is Slopify::Agent", "principal"),
    "G9 narrowed to engineers": ("Slopify::Agent", "Slopify::Engineer"),
    "G9 narrowed to update_customer": ('"delete_customer"', '"update_customer"'),
    "G9 narrowed by a condition": (
        "  resource\n);",
        "  resource\n)\nunless {\n  context.fresh_approver_count >= 1\n};",
    ),
}


def test_every_committed_guide_case_passes() -> None:
    manifest = json.loads((BUNDLE / MANIFEST).read_text(encoding="utf-8"))
    results = run_cases(load_bundle(BUNDLE, sha256_json(manifest)), CASES)
    assert all(r.passed for r in results), render_results(results)
    assert any(c.clause_id == "G9" and c.expect == "deny" and not c.skipped for c in CASES)


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_a_weakened_or_widened_prohibition_is_caught(name: str, tmp_path: Path) -> None:
    directory = tmp_path / "bundle"
    shutil.copytree(BUNDLE, directory)
    old, new = MUTATIONS[name]
    text = (directory / POLICIES).read_text(encoding="utf-8")
    blocks = re.split(r"(?=^// clause )", text, flags=re.MULTILINE)
    (index,) = [i for i, b in enumerate(blocks) if '@id("G9-prohibited")' in b]
    assert old in blocks[index]
    blocks[index] = "" if new is None else blocks[index].replace(old, new)
    mutated = "".join(blocks)
    (directory / POLICIES).write_text(mutated, encoding="utf-8")
    manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    rules = {
        c: {**r, "policies": [i for i in r["policies"] if f'@id("{i}")' in mutated]}
        for c, r in manifest["rules"].items()
    }
    pin = seal_bundle(directory, manifest["parameters"], {"rules": rules})

    results = run_cases(load_bundle(directory, pin), CASES)

    assert [r for r in results if not r.passed], f"{name!r} survived:\n{render_results(results)}"


def test_the_cli_prints_the_overlap_warning(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from clausewall.cli import main

    monkeypatch.chdir(repo)
    directory = "examples/guide-policies"
    code = main(["compile", "--runbook", f"{directory}/runbook.md", "--policies-dir", directory,
                 "--out", "out"])  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0
    assert "warning [actions] G9 always denies some calls that G6 holds for approval" in out
