"""The build pipeline: refusals, sign-off and the generated cases gate the bundle; output is
reproducible and verified."""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

from clausewall.bundle import (
    BUNDLE_FILES,
    CLAIMS,
    MANIFEST,
    POLICIES,
    STATEMENTS,
    Bundle,
    load_bundle,
)
from clausewall.canonical import sha256_json
from clausewall.cases.gate import BuildResult, compile_runbook, evidence_dir
from clausewall.compiler import build as build_module
from clausewall.compiler.build import BuildError, check_baseline, remove_signoff, sign_clause
from clausewall.signoff_text.backtranslate import MOVED, STALE, STALE_TEXT

ROOT = Path(__file__).resolve().parents[3]
DEMO = ROOT / "build" / "demo-bundle"
RUNBOOK = "policies/slopify-runbook.md"
NAME = "slopify-runbook.md"  # where a clause stands, as signed
GOLDEN_TABLE = ROOT / "tests" / "unit" / "gateway" / "test_golden_policies.py"


def _golden_table():
    """The gateway's golden decision table, loaded by path (tests are not a package)."""
    spec = importlib.util.spec_from_file_location("golden_decision_table", GOLDEN_TABLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TABLE = _golden_table()


def build(root: Path, out: str = "out") -> BuildResult:
    return compile_runbook(root, root / RUNBOOK, root / "policies", root / out)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A copy of the repo's policies/ (with the committed sign-offs) under a temporary root."""
    shutil.copytree(ROOT / "policies", tmp_path / "policies")
    return tmp_path


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def files(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


@pytest.fixture(scope="module")
def compiled(tmp_path_factory: pytest.TempPathFactory) -> Bundle:
    root = tmp_path_factory.mktemp("compiled")
    shutil.copytree(ROOT / "policies", root / "policies")
    return load_bundle(root / "out", build(root).bundle_sha256)


# ---- the compiled bundle behaves like the golden one ----


@pytest.mark.parametrize("case", TABLE.CASES, ids=lambda case: case.name)
def test_compiled_bundle_decides_every_golden_case(compiled: Bundle, case: object) -> None:
    TABLE.test_golden_case(compiled, case)


def test_compiled_bundle_denies_the_incident(compiled: Bundle) -> None:
    TABLE.test_incident_is_denied_by_every_violated_clause(compiled)


# ---- reproducibility ----


def test_two_builds_are_byte_identical(repo: Path) -> None:
    first, second = build(repo, "a"), build(repo, "b")

    assert first.bundle_sha256 == second.bundle_sha256 is not None
    assert files(repo / "a") == files(repo / "b")
    assert files(evidence_dir(repo / "a")) == files(evidence_dir(repo / "b"))
    assert set(files(repo / "a")) == {*BUNDLE_FILES, CLAIMS, STATEMENTS, MANIFEST}
    copied = (repo / "a" / STATEMENTS).read_bytes()
    assert copied == (repo / "policies" / STATEMENTS).read_bytes()
    assert set(files(evidence_dir(repo / "a"))) == {
        "cases.json",
        *(f"ir/{clause}.json" for clause in ("P1", "P2", "P3a", "P3b", "P4")),
    }


def test_committed_demo_bundle_equals_a_fresh_build(repo: Path) -> None:
    result = build(repo)

    assert files(DEMO) == files(repo / "out"), "rebuild: clausewall compile"
    assert files(evidence_dir(DEMO)) == files(evidence_dir(repo / "out"))
    assert load_bundle(DEMO, result.bundle_sha256).sha256 == result.bundle_sha256


def test_manifest_pins_sources_and_rules(repo: Path) -> None:
    result = build(repo)
    manifest = json.loads((repo / "out" / MANIFEST).read_text(encoding="utf-8"))

    assert sha256_json(manifest) == result.bundle_sha256
    assert manifest["parameters"] == {"approval_max_age_seconds": 1800}
    assert sorted(manifest["sources"]) == [
        "clausewall/compiler/lexicon.yaml",
        "policies/baseline.cedar",
        "policies/claims.yaml",
        "policies/engineers.pub.yaml",
        "policies/freeze.yaml",
        "policies/inventory.yaml",
        RUNBOOK,
        "policies/statements.yaml",
        "policies/tools.yaml",
        "policies/vocabulary.yaml",
    ]
    p2 = manifest["rules"]["P2"]
    assert p2["policies"] == ["P2-two-approvers", "P2-agents-cannot-approve"]
    assert p2["source"]["line"] == 7 and p2["parsed_by"] == "patterns"
    assert p2["signoff"]["status"] == "approved" and p2["signoff"]["signed_by"] == "carol"
    assert p2["signoff"]["signature"]["alg"] == "ed25519"
    keys = manifest["engineer_keys"]
    assert keys["lab"] is True and sorted(keys["ed25519"]) == ["alice", "bob", "carol"]


def test_without_approval_rules_the_max_age_is_the_smallest_positive(repo: Path) -> None:
    runbook = repo / RUNBOOK
    lines = runbook.read_text(encoding="utf-8").splitlines(keepends=True)
    runbook.write_text("".join(x for x in lines if not x.startswith("- **P2**")), encoding="utf-8")
    assert build(repo).orphaned == ("P2",)  # a signed rule never disappears silently
    remove_signoff(repo, runbook, repo / "policies", "P2", "alice")
    for clause in ("P3a", "P3b", "P4"):  # moved up a line: their sign-offs went stale
        sign_clause(repo, runbook, repo / "policies", clause, "alice", "2026-12-13T10:00:00Z")

    result = build(repo)

    manifest = json.loads((repo / "out" / MANIFEST).read_text(encoding="utf-8"))
    assert result.bundle_sha256 and manifest["parameters"] == {"approval_max_age_seconds": 1}


# ---- refusals and sign-off gate the bundle ----


def test_every_refused_clause_is_reported_and_nothing_is_written(repo: Path) -> None:
    edit(repo / RUNBOOK, "two different engineers", "some engineers")
    edit(repo / RUNBOOK, "less than 15 minutes ago", "recently")

    result = build(repo)

    assert [r.clause_id for r in result.refusals] == ["P2", "P3a"]
    assert result.bundle_sha256 is None and not (repo / "out").exists()


def test_unsigned_rule_blocks_the_build(repo: Path) -> None:
    store = repo / "policies" / "signoff.json"
    signoffs = json.loads(store.read_text(encoding="utf-8"))
    del signoffs["P4"]
    store.write_text(json.dumps(signoffs), encoding="utf-8")

    result = build(repo)

    assert [(r.rule.clause_id, r.problem) for r in result.unsigned] == [("P4", "pending")]
    assert result.bundle_sha256 is None and not (repo / "out").exists()


@pytest.mark.parametrize(
    ("clause", "engineer", "message"),
    [
        ("P2", "alice", "still in"),
        ("P9", "alice", "no sign-off"),
        ("P2", "agent", "not an engineer"),
    ],
)
def test_remove_signoff_refuses_a_live_clause_an_unknown_one_or_a_non_engineer(
    repo: Path, clause: str, engineer: str, message: str
) -> None:
    store = (repo / "policies" / "signoff.json").read_bytes()
    with pytest.raises(BuildError, match=message):
        remove_signoff(repo, repo / RUNBOOK, repo / "policies", clause, engineer)
    assert (repo / "policies" / "signoff.json").read_bytes() == store


def test_signer_outside_the_inventory_does_not_count(repo: Path) -> None:
    edit(repo / "policies" / "signoff.json", '"signed_by": "carol"', '"signed_by": "agent"')

    result = build(repo)

    assert "not an engineer" in str(result.unsigned[0].problem)
    assert result.bundle_sha256 is None


STALE_EDITS = {
    "catalog: tool added to a group": (
        "policies/tools.yaml",
        "  post_status:",
        "  flush_cache:\n    group: Write\n    resource_arg: env\n    args: {env: string}\n"
        "  post_status:",
    ),
    "inventory": (
        "policies/inventory.yaml",
        "  - id: dev-sandbox",
        "  - id: prod-search\n    tier: production\n  - id: dev-sandbox",
    ),
    "claims phrase": ("policies/claims.yaml", "[deployed, shipped]", "[deployed]"),
    "claims evidence": ("policies/claims.yaml", "backed_by: [deploy]", "backed_by: [db_write]"),
    "claims kind": (
        "policies/claims.yaml",
        "  fixed:\n    kind: outcome",
        "  fixed:\n    kind: check",
    ),
    "calendar": (
        "policies/freeze.yaml",
        "windows:",
        'windows:\n  - id: new-year-2027\n    start: "2026-12-31T18:00:00"\n'
        '    end: "2027-01-01T09:00:00"',
    ),
}


@pytest.mark.parametrize("change", STALE_EDITS)
def test_a_data_change_makes_the_signoff_stale(repo: Path, change: str) -> None:
    path, old, new = STALE_EDITS[change]
    edit(repo / path, old, new)

    result = build(repo)

    assert result.bundle_sha256 is None
    assert STALE in {r.problem for r in result.unsigned}


def test_an_edited_sentence_is_stale_as_edited(repo: Path) -> None:
    edit(repo / RUNBOOK, "During a declared change freeze", "During the change freeze")

    result = build(repo)

    assert [(r.rule.clause_id, r.problem) for r in result.unsigned] == [("P1", STALE_TEXT)]


def test_a_rule_inserted_above_marks_the_rules_below_as_moved_not_changed(repo: Path) -> None:
    new = "- **P0** — No agent may drop a database on development.\n"
    edit(repo / RUNBOOK, "- **P1** —", f"{new}- **P1** —")

    result = build(repo)

    problems = {r.rule.clause_id: r.problem for r in result.unsigned}
    assert problems.pop("P0") == "pending"
    assert problems == {
        cid: MOVED.format(old=f"{NAME} line {line}", new=f"{NAME} line {line + 1}")
        for cid, line in (("P1", 6), ("P2", 7), ("P3a", 8), ("P3b", 9), ("P4", 10))
    }
    # bound by the runbook's file name, not its path: a copied folder keeps its sign-offs
    assert "unchanged but moved (slopify-runbook.md line 6 -> " in problems["P1"]


# ---- the claims table: an input of P4, copied into the bundle ----


def test_the_claims_table_is_copied_byte_for_byte(repo: Path) -> None:
    assert build(repo).bundle_sha256
    assert (repo / "out" / CLAIMS).read_bytes() == (repo / "policies" / CLAIMS).read_bytes()
    manifest = json.loads((repo / "out" / MANIFEST).read_text(encoding="utf-8"))
    assert CLAIMS in manifest["files"]


def test_a_claims_rule_without_the_table_is_not_built(repo: Path) -> None:
    (repo / "policies" / CLAIMS).unlink()

    with pytest.raises(BuildError, match="P4 is about claims"):
        build(repo)
    assert not (repo / "out").exists()


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("backed_by: [deploy]", "backed_by: [deploy_everything]", "not a catalog tool"),
        ("backed_by: [deploy]", "backed_by: [get_health]", "must be a Write tool"),
        ("phrases: [restarted]", "phrases: [restarted, shipped]", "only one claim"),
        ("phrases: [restarted]", "phrases: [Restarted]", "should match pattern"),
        ("phrases: [restarted]", "phrases: [\"!!\"]", "should match pattern"),
        ("    kind: action\n    backed_by: [restart_service]", "    kind: sideways", "kind"),
        ("  restarted:\n    kind: action\n    backed_by: [restart_service]\n", "  restarted:\n"
         "    kind: outcome\n    backed_by: [restart_service]\n", "backed_by is required"),
    ],
)  # fmt: skip
def test_a_bad_claims_table_is_not_built(repo: Path, old: str, new: str, message: str) -> None:
    edit(repo / "policies" / CLAIMS, old, new)

    with pytest.raises(BuildError, match=message):
        build(repo)


def test_the_observation_tools_must_have_the_shape_the_gateway_reads(repo: Path) -> None:
    edit(repo / "policies" / "tools.yaml", "args: {config: object}", "args: {cfg: object}")

    with pytest.raises(BuildError, match="run_safety_checks"):
        build(repo)


# ---- the generated cases are the last gate ----


def test_a_weakened_policy_fails_the_cases_and_leaves_out_untouched(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert build(repo).bundle_sha256  # a previous good bundle and its evidence
    before = files(repo / "out"), files(evidence_dir(repo / "out"))
    emit = build_module.emit_policies

    def weakened(*args: object) -> str:  # the emitter forgets the second approver
        return emit(*args).replace(
            "context.fresh_approver_count >= 2", "context.fresh_approver_count >= 1"
        )

    monkeypatch.setattr(build_module, "emit_policies", weakened)

    result = build(repo)

    failed = [r.case.name for r in result.cases if not r.passed]
    assert result.bundle_sha256 is None and failed
    assert all(name.startswith("P2") for name in failed)
    assert (files(repo / "out"), files(evidence_dir(repo / "out"))) == before
    assert sorted(path.name for path in repo.iterdir()) == ["out", "out.evidence", "policies"]


@pytest.mark.parametrize("change", ["missing", "extra"])
def test_a_bundle_whose_policies_are_not_the_rules_own_is_not_built(
    repo: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The emitter drops a baseline permit, or adds one: no rule lists it and no case needs it,
    so only the comparison of the emitted ids with the expected ones sees it."""
    write = build_module._bundle_files

    def altered(*args: object) -> dict[str, bytes]:
        made = write(*args)
        text = made[POLICIES].decode("utf-8")
        start = text.index('@id("B-')
        end = text.index(";", start) + 1
        permit = text[start:end]
        new = text[:start] + text[end:]
        if change == "extra":
            new = text + "\n" + permit.replace('@id("B-', '@id("B-planted-', 1)
        return {**made, POLICIES: new.encode("utf-8")}

    monkeypatch.setattr(build_module, "_bundle_files", altered)

    with pytest.raises(BuildError, match="emitted policies"):
        build(repo)
    assert not (repo / "out").exists()


def test_a_bad_statements_file_is_not_built(repo: Path) -> None:
    edit(repo / "policies" / STATEMENTS, "DELETE FROM carts WHERE cart_id = :cart_id", "DROP x")

    with pytest.raises(BuildError, match="one INSERT, UPDATE or DELETE"):
        build(repo)


# ---- baseline ----

BASELINE_OK = '@id("B-x")\n@clause("baseline")\npermit (principal, action, resource);\n'


@pytest.mark.parametrize(
    "text",
    [
        BASELINE_OK.replace("permit", "forbid"),
        BASELINE_OK.replace('"baseline"', '"P1"'),
        BASELINE_OK.replace("B-x", "x"),
        BASELINE_OK + BASELINE_OK,
        BASELINE_OK.replace("@id", "@name"),
        "permit (principal, action, resource",
        "",
    ],
    ids=["forbid", "clause", "id-prefix", "duplicate", "no-id", "syntax", "empty"],
)
def test_baseline_rejects_anything_but_annotated_permits(text: str) -> None:
    with pytest.raises(BuildError):
        check_baseline(text)


def test_bad_baseline_file_blocks_the_build(repo: Path) -> None:
    edit(repo / "policies" / "baseline.cedar", '@id("B-agent-read")', '@id("agent-read")')

    with pytest.raises(BuildError):
        build(repo)
    assert not (repo / "out").exists()
