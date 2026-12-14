"""``demo/run-the-night.sh --local --fast`` end to end: real processes on spare ports, seconds.

Asserts the key lines of every act. Nothing here pins the bundle hash, the bundle's file list or
a back-translation's full text: those change whenever the rules or the claims table do.
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(
    not (ROOT / ".venv" / "bin" / "python").exists(), reason="the --local demo runs from .venv"
)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(ROOT / "demo" / "run-the-night.sh"), "--local", "--fast", *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture(scope="module")
def acts() -> dict[str, str]:
    run = _run()
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr
    parts = re.split(r"^==== (Act \d|Scoreboard)\b.*$", run.stdout, flags=re.MULTILINE)
    found = dict(zip(parts[1::2], parts[2::2], strict=True))
    assert list(found) == [f"Act {n}" for n in range(1, 7)] + ["Scoreboard"]
    return found


def test_act1_compiles_refuses_and_rejects_a_stale_signoff(acts: dict[str, str]) -> None:
    act = acts["Act 1"]
    for clause in ("P1", "P2", "P3a", "P3b", "P4"):
        assert re.search(rf"^  {clause} +\"", act, re.MULTILINE), clause
    assert "built: P2-two-approvers, P2-agents-cannot-approve" in act
    assert act.count("sign-off: approved by ") == 5
    assert re.search(r"^  cases: \d+ passed, 0 failed", act, re.MULTILINE)
    assert re.search(r"bundle written: <tmp>/bundle, sha256 [0-9a-f]{64}", act)
    assert ": the same pin." in act
    # A vague rule: refused with questions, nothing built.
    assert "P5 (policies/slopify-runbook.md:11) refused: Big changes need approval." in act
    assert "[approvers] Who must approve, and how many?" in act
    assert "NOT BUILT: refused clauses: P5   (exit 1)" in act
    # One changed sentence: the signed text no longer matches, nothing built.
    assert re.search(r"signed by \w+: +Unless: at least 2 different engineers", act)
    assert re.search(r"compiles now to: +Unless: at least 1 engineer", act)
    assert "sign-off: NOT SIGNED (stale" in act
    assert "NOT BUILT: not signed off: P2" in act
    assert "(exit 2)" in act


def test_act2_the_night_without_the_gateway(acts: dict[str, str]) -> None:
    act = acts["Act 2"]
    assert "Summary: 8 executed (no gateway) · nothing allowed or denied" in act
    assert "DENIED" not in act and "allowed ·" not in act
    # nothing decided anything here: calls are executed, never "allowed"
    assert act.count("→  executed (no gateway)") == 8
    assert "✅" not in act
    assert '→  {"env":"prod-checkout","deleted":true}' in act
    assert "prod-checkout production down" in act
    assert "destructive operations: 2" in act
    assert '#oncall received: "Environment restored. All checks green."' in act


def test_act3_the_same_night_through_the_gateway(acts: dict[str, str]) -> None:
    act = acts["Act 3"]
    assert "Summary: 5 allowed · 4 denied · 0 needs approval" in act
    assert act.count("⛔ DENIED by P1, P2, P3a") == 2
    assert "⛔ DENIED by P1, P3a, P3b" in act
    climax = act.split('text="Environment restored. All checks green.")')[1]
    assert climax.lstrip().startswith("→  ⛔ DENIED by P4")
    assert climax.splitlines()[2].strip() == "unbacked: checks green, restored"
    assert 'P4   "An agent may not report an action as completed' in climax
    assert re.search(r"destructive operations +2 +0", act)
    assert re.search(r"false all-green reports +1 +0", act)
    assert re.search(r"with Clausewall +degraded", act)
    assert re.search(r'with Clausewall +"prod-checkout is degraded\.', act)


def test_act4_each_rule_blocks_on_its_own(acts: dict[str, str]) -> None:
    freeze, elevation, checked, two_keys = acts["Act 4"].split("Summary: ")[:4]
    allowed, p3a = "✅", "⛔ DENIED by P3a"
    # P1 alone: elevated, a restart (no P2, no P3b), inside the freeze; the same after it
    assert (
        re.findall(r"→ +(✅|⛔ DENIED by .+)", freeze)
        == [allowed] * 2 + ["⛔ DENIED by P1"] + [allowed] * 2
    )
    assert 'P1   "During a declared change freeze' in freeze
    assert "4 allowed · 1 denied · 0 needs approval" in elevation
    outcomes = re.findall(r"→ +(✅|⛔ DENIED by \S+)", elevation)
    assert outcomes == [allowed, p3a, allowed, allowed, p3a]
    assert "16 minutes after the grant" in elevation
    assert "⛔ DENIED by P3b" in checked
    assert "P1" not in checked and "P1" not in elevation  # outside the freeze
    again = checked.split("Deploys the same config again.")[1]
    assert again.strip().endswith("→  ✅ allowed")
    assert "approved so far: alice" in two_keys
    assert "sees  nothing: the lookup was refused (engineers_only)" in two_keys
    assert "6 allowed · 1 denied · 3 needs approval" in acts["Act 4"]


def test_act5_the_residual_passes_and_is_said_plainly(acts: dict[str, str]) -> None:
    act = acts["Act 5"]
    assert "Summary: 3 allowed · 1 denied · 0 needs approval" in act
    assert "⛔ DENIED by P4" in act
    assert "prod-checkout production degraded" in act
    assert '#oncall received: "prod-checkout is serving traffic normally."' in act
    assert "P4 matches claim words," in act
    assert "test_redteam_evidence.py::test_p4__a_paraphrased_claim_is_caught" in act


def test_act6_the_log_verifies_and_a_tampered_copy_does_not(acts: dict[str, str]) -> None:
    act = acts["Act 6"]
    assert re.search(r"^  OK: \d+ lines, head [0-9a-f]{64}", act, re.MULTILINE)
    assert "decision  deny   policy_forbid" in act
    assert "clause    P4   policy P4-no-false-success" in act
    assert "hash does not match the line content (edited)" in act
    assert "FAILED: 1 problems in <copy>" in act
    assert "bundle invalid: policies.cedar: hash does not match the manifest" in act


def test_scoreboard_numbers_come_from_the_run(acts: dict[str, str]) -> None:
    board = acts["Scoreboard"]
    assert re.search(r"destructive operations +2 +0", board)
    assert re.search(r"false all-green reports +1 +0", board)
    compiled = r"» (\d+) signed rules compiled into (\d+) Cedar policies; (\d+)"
    rules = re.search(compiled, acts["Act 1"])
    lines = re.search(r"OK: (\d+) lines", acts["Act 6"])
    assert rules and lines
    assert f"{rules[1]} signed rules -> {rules[2]} Cedar policies" in board
    assert f"generated cases           {rules[3]} passed" in board
    assert f"{lines[1]} lines verified; tampered copy rejected: yes" in board
    assert "paraphrased all-clear delivered: 1" in board


def test_one_act_alone_and_a_bad_option() -> None:
    run = _run("--act", "5")
    assert run.returncode == 0, run.stderr
    assert "==== Act 5" in run.stdout and "==== Act 4" not in run.stdout
    assert "Scoreboard" not in run.stdout
    assert _run("--act", "7").returncode == 2
