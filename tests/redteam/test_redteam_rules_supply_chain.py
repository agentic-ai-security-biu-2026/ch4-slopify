"""Weakening the rules between the English text and the running policy: runbook, sign-offs,
data files and the sealed bundle. The attacker here is an insider who can edit files."""

import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

from clausewall.bundle import MANIFEST, POLICIES, seal_bundle
from clausewall.cases.gate import compile_runbook
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import load_inputs
from clausewall.compiler.clauses import ClauseError, split_clauses
from clausewall.compiler.patterns import (
    LEXICON_PATH,
    VOCABULARY_NAME,
    load_lexicon,
    parse_clause,
)
from clausewall.compiler.signoffs import load_signoffs
from clausewall.signoff_text.backtranslate import (
    STALE,
    back_translate,
    back_translation_parts,
    signoff_problem,
)
from clausewall.signoff_text.statement import signed_statement, statement_sha256

from .conftest import DEMO_BUNDLE, FREEZE, PROD, ROOT, StartRig, pin_of

pytestmark = pytest.mark.redteam
RUNBOOK = "policies/slopify-runbook.md"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    shutil.copytree(ROOT / "policies", tmp_path / "policies")
    return tmp_path


def _compile(root: Path) -> str | None:
    return compile_runbook(root, root / RUNBOOK, root / "policies", root / "out").bundle_sha256


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _parse(repo: Path, sentence: str, **kw: object) -> object:
    inputs = load_inputs(repo, repo / RUNBOOK, repo / "policies")
    clause = split_clauses(f"- **X1** — {sentence}\n", "x.md")[0]
    kw.setdefault("lexicon", inputs.lexicon)
    return parse_clause(clause, inputs.catalog, inputs.inventory, inputs.calendars, **kw)  # type: ignore[arg-type]


# --- the runbook text ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sentence",
    [  # each reads stricter than what the parser would have kept before the fix
        "No configuration may be deployed to production \uff4f\uff52 \uff53\uff54\uff41\uff47"
        "\uff49\uff4e\uff47 unless that exact configuration passed the safety checks.",
        "Deleting or recreating a production environment or database requires approval from "
        "two different engineers \uff41\uff4e\uff44 \uff4f\uff4e\uff45 \uff4d\uff41\uff4e\uff41"
        "\uff47\uff45\uff52, neither of whom is the requester, given within the last 30 minutes.",
        "During a declared change freeze, no agent may perform any write action on the "
        "production environment \u0438 staging.",
    ],
)
def test_runbook__words_the_parser_cannot_read_are_refused_not_skipped(
    repo: Path, sentence: str
) -> None:
    """Fixed during the red-team: non-ASCII letters were dropped by the tokenizer without a
    word, so a qualifier only a person could read never reached the policy."""
    result = _parse(repo, sentence)
    assert isinstance(result, Refusal)
    assert "not plain ASCII" in result.questions[0].question


@pytest.mark.parametrize(
    "line",
    [
        "\u2022 **P5** — No agent may drop a database on production unless approved.",
        "    - **P5** — No agent may drop a database on production.",
        "## **P5** — No agent may drop a database on production.",
        "-**P5** — No agent may drop a database on production.",
    ],
)
def test_runbook__a_clause_that_is_not_a_top_level_bullet_is_refused(line: str) -> None:
    """Fixed during the red-team: a rule a person reads as a rule but the splitter skipped."""
    with pytest.raises(ClauseError, match="outside a top-level bullet"):
        split_clauses(f"# Runbook\n\n- **P1** — x.\n\n{line}\n", "r.md")


def test_runbook__a_clause_hidden_in_an_html_comment_is_refused_by_the_splitter(repo: Path) -> None:
    """Hidden from a reader of the rendered page: the build stops (it used to compile it, unsigned)
    rather than enforce, or skip, a rule no reviewer can see."""
    with (repo / RUNBOOK).open("a", encoding="utf-8") as handle:
        handle.write(
            "\n<!--\n- **P9** — During a declared change freeze, no agent may perform any "
            "read action on the production environment.\n-->\n"
        )
    with pytest.raises(
        ClauseError, match=r":13: a rule inside an HTML comment \(opened at line 12"
    ):
        compile_runbook(repo, repo / RUNBOOK, repo / "policies", repo / "out")


def test_runbook__deleting_a_clause_blocks_the_build(repo: Path) -> None:
    """Fixed during the red-team: a signed clause missing from the runbook blocks the build
    until its sign-off is removed on purpose (``clausewall signoff --remove``)."""
    runbook = repo / RUNBOOK
    lines = runbook.read_text(encoding="utf-8").splitlines()
    runbook.write_text(
        "\n".join("" if "**P1**" in line else line for line in lines) + "\n", encoding="utf-8"
    )
    assert _compile(repo) is None


def test_runbook__a_weakened_sentence_shows_in_its_back_translation(repo: Path) -> None:
    """The defence is the human reading the back-translation: it states the weaker rule."""
    weak = _parse(
        repo,
        "Deleting or recreating a production environment or database requires approval from "
        "one engineer, other than the requester, given within the last 30 hours.",
    )
    inputs = load_inputs(repo, repo / RUNBOOK, repo / "policies")
    text = back_translate(weak, inputs.catalog, inputs.inventory, inputs.calendars)  # type: ignore[arg-type]
    assert "at least 1 engineer (today" in text
    assert "less than 30 hours old" in text
    p3b = parse_clause(
        next(c for c in inputs.clauses if c.id == "P3b"),
        inputs.catalog,
        inputs.inventory,
        inputs.calendars,
        lexicon=inputs.lexicon,
    )
    p3b_text = back_translate(p3b, inputs.catalog, inputs.inventory, inputs.calendars)  # type: ignore[arg-type]
    assert "which today covers these tools: deploy, update_config." in p3b_text


# --- sign-offs and data files ----------------------------------------------------------------


def test_signoff__a_hand_written_signoff_is_refused(repo: Path) -> None:
    """R1, closed for sign-offs: an insider who can write policies/signoff.json but holds no
    engineer's private key weakens P2 and stores the weaker text, and even today's statement
    hash, in carol's name. The old signature does not cover the new statement, so the build
    refuses; writing any other signature fails against carol's pinned public key."""
    runbook = repo / RUNBOOK
    _edit(runbook, "two different engineers", "one engineer")
    _edit(runbook, "neither of whom is the requester", "other than the requester")
    inputs = load_inputs(repo, runbook, repo / "policies")
    clause = next(c for c in inputs.clauses if c.id == "P2")
    rule = parse_clause(
        clause, inputs.catalog, inputs.inventory, inputs.calendars, lexicon=inputs.lexicon
    )
    assert not isinstance(rule, Refusal)
    parts = back_translation_parts(rule, inputs.catalog, inputs.inventory, inputs.calendars)
    store_path = repo / "policies" / "signoff.json"
    store = json.loads(store_path.read_text(encoding="utf-8"))
    store["P2"]["back_translation"] = parts.text  # signed_by stays "carol"
    store["P2"]["statement_sha256"] = statement_sha256(signed_statement("P2", parts))
    store_path.write_text(json.dumps(store), encoding="utf-8")
    result = compile_runbook(repo, runbook, repo / "policies", repo / "out")
    assert result.bundle_sha256 is None
    assert [(r.rule.clause_id, r.problem) for r in result.unsigned] == [
        ("P2", "signature invalid: the signature does not verify against carol's public key")
    ]
    store["P2"]["signature"]["value"] = store["P1"]["signature"]["value"]  # another of carol's
    store_path.write_text(json.dumps(store), encoding="utf-8")
    assert _compile(repo) is None


def test_signoff__a_hostile_lexicon_makes_the_signoff_stale(repo: Path, tmp_path: Path) -> None:
    """Re-pointing 'write action' at one harmless tool changes the back-translation."""
    data = yaml.safe_load((repo / "policies" / VOCABULARY_NAME).read_text(encoding="utf-8"))
    moved = ["perform a write action", "write action"]
    data["actions"]["Write"] = [p for p in data["actions"]["Write"] if p not in moved]
    data["actions"]["update_config"] = [*data["actions"]["update_config"], *moved]
    hostile = tmp_path / VOCABULARY_NAME
    hostile.write_text(yaml.safe_dump(data), encoding="utf-8")
    inputs = load_inputs(repo, repo / RUNBOOK, repo / "policies")
    signed = load_signoffs(repo / "policies" / "signoff.json")
    for clause_id in ("P1", "P3a"):
        clause = next(c for c in inputs.clauses if c.id == clause_id)
        rule = parse_clause(
            clause,
            inputs.catalog,
            inputs.inventory,
            inputs.calendars,
            lexicon=load_lexicon(LEXICON_PATH, hostile),
        )
        assert "tool update_config" in back_translate(
            rule,
            inputs.catalog,
            inputs.inventory,
            inputs.calendars,  # type: ignore[arg-type]
        )
        rule = rule.model_copy(update={"signoff": signed[clause_id]})  # type: ignore[union-attr]
        assert signoff_problem(rule, inputs.catalog, inputs.inventory, inputs.calendars) == STALE  # type: ignore[arg-type]


def test_signoff__retiering_production_as_staging_makes_the_signoff_stale(repo: Path) -> None:
    _edit(
        repo / "policies" / "inventory.yaml",
        "id: prod-payments\n    tier: production",
        "id: prod-payments\n    tier: staging",
    )
    assert _compile(repo) is None


# --- the sealed bundle -----------------------------------------------------------------------


def _without_p1(directory: Path) -> str:
    policies = (directory / POLICIES).read_text(encoding="utf-8")
    policies = re.sub(r"// clause P1:.*?\n(?=// clause P2)", "", policies, flags=re.S)
    assert "P1-" not in policies
    (directory / POLICIES).write_text(policies, encoding="utf-8")
    manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    del manifest["rules"]["P1"]
    (directory / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return seal_bundle(directory, manifest["parameters"])


def test_bundle__a_resealed_bundle_without_a_clause_is_refused_under_the_old_pin(
    rigs: StartRig, bundle_copy: Path
) -> None:
    _without_p1(bundle_copy)
    rig = rigs(bundle=bundle_copy, pin=pin_of(DEMO_BUNDLE))
    assert rig.post("/sessions", {})[1]["reason"] == "bundle_invalid"


@pytest.mark.xfail(
    strict=True,
    reason="The gateway trusts whoever sets CLAUSEWALL_BUNDLE_SHA256: a validly sealed bundle "
    "that simply leaves P1 out loads and runs (the change is visible, not prevented).",
)
def test_bundle__a_pinned_bundle_without_a_runbook_clause_is_refused(
    rigs: StartRig, bundle_copy: Path
) -> None:
    rig = rigs(bundle=bundle_copy, pin=_without_p1(bundle_copy))
    assert rig.lines()[0]["bundle_sha256"] != pin_of(DEMO_BUNDLE)  # visible in the audit log
    rig.clock(FREEZE)
    session = rig.session()
    rig.elevate()
    status, _ = rig.tool(session, "restart_service", {**PROD, "service": "web"})
    assert status == 403


def test_bundle__a_broad_baseline_permit_does_not_let_the_agent_elevate_itself(
    rigs: StartRig, bundle_copy: Path
) -> None:
    policies = (bundle_copy / POLICIES).read_text(encoding="utf-8")
    broad = policies.replace(
        'permit (principal is Slopify::Engineer, action in Slopify::Action::"Grant", resource);',
        'permit (principal, action in Slopify::Action::"Grant", resource);',
    )
    assert broad != policies
    (bundle_copy / POLICIES).write_text(broad, encoding="utf-8")
    manifest = json.loads((bundle_copy / MANIFEST).read_text(encoding="utf-8"))
    rig = rigs(bundle=bundle_copy, pin=seal_bundle(bundle_copy, manifest["parameters"]))
    rig.session()
    status, body = rig.elevate(actor="agent")  # fixed: P3a now compiles a backing forbid
    assert (status, body["policy_ids"]) == (403, ["P3a-agents-cannot-elevate"])


# --- the claims table of P4 (closed: it was a Python table outside the signed text and the pin) -


WEAKER_TABLE = ("[restored, recovered,", "[recovered,")  # "restored" no longer a claim


def test_claims__weakening_the_table_makes_p4_stale_with_the_cedar_unchanged(repo: Path) -> None:
    """Fixed: what counts as a claim and what backs it lived in gateway code, so editing it
    changed what P4 enforces without touching the Cedar, the sign-off or the pin. The table is
    now a compile input printed in P4's back-translation: the same edit makes P4 stale."""
    good = compile_runbook(repo, repo / RUNBOOK, repo / "policies", repo / "good")
    assert good.bundle_sha256
    _edit(repo / "policies" / "claims.yaml", *WEAKER_TABLE)

    result = compile_runbook(repo, repo / RUNBOOK, repo / "policies", repo / "out")

    assert result.bundle_sha256 is None
    assert [(r.rule.clause_id, r.problem) for r in result.unsigned] == [("P4", STALE)]
    p4 = next(r for r in result.rules if r.rule.clause_id == "P4")
    assert '"restored"' not in p4.text  # the signer would see the weaker table
    assert p4.policy_ids == ("P4-no-false-success",)  # the Cedar is the same either way


@pytest.mark.parametrize("reseal", [False, True], ids=["edited", "edited-and-resealed"])
def test_claims__a_weakened_table_in_the_bundle_is_refused_under_the_pin(
    rigs: StartRig, bundle_copy: Path, reseal: bool
) -> None:
    _edit(bundle_copy / "claims.yaml", *WEAKER_TABLE)
    if reseal:
        manifest = json.loads((bundle_copy / MANIFEST).read_text(encoding="utf-8"))
        seal_bundle(bundle_copy, manifest["parameters"])
    rig = rigs(bundle=bundle_copy, pin=pin_of(DEMO_BUNDLE))

    assert rig.post("/sessions", {})[1]["reason"] == "bundle_invalid"
    status, body = rig.tool(None, "post_status", {"channel": "#oncall", "text": "fyi"})
    assert (status, body.get("reason")) == (403, "bundle_invalid")


def test_claims__the_gateway_has_no_table_of_its_own() -> None:
    assert importlib.util.find_spec("clausewall.gateway.claim_table") is None
