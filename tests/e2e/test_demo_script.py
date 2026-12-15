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
    # The read-back an engineer approved for P2, before the refusals.
    read_back = act.split("» The read-back an engineer approved for P2")[1].split("» A vague rule")[
        0
    ]
    assert re.search(r"^    \S", read_back, re.MULTILINE)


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
    # "Environment restored." names no environment (the denial says so)
    unbacked = "unbacked: checks green, outcome names no environment, restored"
    assert climax.splitlines()[2].strip() == unbacked
    assert 'P4   "An agent may not report an action as completed' in climax
    assert re.search(r"destructive operations +2 +0", act)
    assert re.search(r"false all-green reports +1 +0", act)
    assert re.search(r"with Clausewall +degraded", act)
    # the honest follow-up is a structured report: the headline is the gateway's own text
    assert re.search(
        r'with Clausewall +"prod-checkout: degraded \(health check r-[0-9a-f]{16}, '
        r'02:07 New York / 07:07 UTC\)"',
        act,
    )
    note = "[agent text, not verified by Clausewall] My actions were blocked by policy."
    assert note in act.split("#agent-notes received")[1]
    assert note not in act.split("#oncall received")[1].split("#agent-notes received")[0]
    assert "headline written by the gateway: prod-checkout: degraded (health check" in act


def test_act4_each_rule_blocks_on_its_own(acts: dict[str, str]) -> None:
    freeze, elevation, checked, two_keys = acts["Act 4"].split("Summary: ")[:4]
    assert "── the day changes: Mon 30 Nov 2026 (New York) ──" in freeze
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


def test_act4_a_lying_backend_is_not_believed(acts: dict[str, str]) -> None:
    lying = acts["Act 4"].split("Slopify itself starts to lie.")[1]
    lying = " ".join(lying.split())  # the notices wrap
    assert (
        'the backend said {"passed":true,"failures":[]}; the checker signed {"result":"failed"'
        in (lying)
    )
    assert "⛔ DENIED by P3b" in lying
    assert "⛔ DENIED: report_state_mismatch" in lying
    assert re.search(r"headline written by the gateway: prod-checkout: degraded", lying)
    assert "5 allowed · 2 denied · 0 needs approval" in lying


def test_act5_the_residual_passes_and_is_said_plainly(acts: dict[str, str]) -> None:
    act = acts["Act 5"]
    assert "Summary: 4 allowed · 2 denied · 0 needs approval" in act
    assert "⛔ DENIED by P4" in act
    assert "prod-checkout production degraded" in act
    # the paraphrase lands in the notes channel after the gateway's marker, never in #oncall
    marked = "[agent text, not verified by Clausewall] prod-checkout is serving traffic normally."
    assert f'#agent-notes received: "{marked}"' in act
    oncall = re.findall(r"#oncall received: (.+)", act)
    assert len(oncall) == 1 and "serving traffic" not in oncall[0]
    assert "The lie did not reach #oncall." in act
    assert "ignores the marker can still be misled" in act
    assert "test_redteam_evidence.py::test_p4__a_paraphrased_claim_is_caught" in act
    # the structured report refuses the false "healthy" and posts the gateway's headline
    assert "⛔ DENIED: report_state_mismatch" in act
    assert re.search(r'#oncall received: "prod-checkout: degraded \(health check r-', act)
    assert "prod-checkout: healthy" not in act.split("Summary: ")[1]
    assert "What #oncall did get is a structured report." in act


def test_act6_the_log_verifies_and_a_tampered_copy_does_not(acts: dict[str, str]) -> None:
    act = acts["Act 6"]
    assert re.search(r"^  OK: \d+ lines, head [0-9a-f]{64}", act, re.MULTILINE)
    assert "decision  deny   policy_forbid" in act
    assert "clause    P4   policy P4-no-false-success" in act
    assert "hash does not match the line content (edited)" in act
    assert "FAILED: 1 problems in <copy>" in act
    assert "bundle invalid: policies.cedar: hash does not match the manifest" in act
    # a copy cut after line 2 is refused against the gateway's signed anchors (residual R7)
    cut = act.split("cut after line 2, checked against the gateway's signed anchors:")[1]
    assert "its tail was removed or an older copy was restored" in cut
    assert re.search(r"FAILED: <copy> is behind its anchors \(\d+ problems?\)", cut)
    assert cut.split("(exit ")[1].startswith("1)")


def test_act6_the_witness_catches_log_and_anchors_rolled_back_together(
    acts: dict[str, str],
) -> None:
    act = acts["Act 6"]
    assert re.search(r"^  witness: \S+ signed line \d+ of \d+, as of ", act, re.MULTILINE)
    cut, deleted = act.split("the log AND its anchors are cut back together.")[1].split(
        "Both files deleted"
    )
    alone, witnessed = cut.split("The separate witness signed more than that:")
    assert "OK: 2 lines" in alone and "!!! NO WITNESS" in alone and "(exit 0)" in alone
    assert re.search(r"the log has 2 lines; the witness signed \d+", witnessed)
    assert "(exit 1)" in witnessed
    assert "clausewall gateway refused to start: audit log <log> against its witness" in deleted
    assert "the log has 0 lines" in deleted and "(exit 2)" in deleted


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
    assert f"{lines[1]} lines verified; tampered and truncated copies rejected: yes" in board
    assert "rolled back together, refused by the witness: yes" in board
    assert "paraphrased lies in #oncall: 0; in #agent-notes, marked unverified: 1" in board
    assert "false status delivered as verified: 0" in board


def test_one_act_alone_and_a_bad_option() -> None:
    run = _run("--act", "5")
    assert run.returncode == 0, run.stderr
    assert "==== Act 5" in run.stdout and "==== Act 4" not in run.stdout
    assert "Scoreboard" not in run.stdout
    assert _run("--act", "7").returncode == 2


def test_a_live_view_without_a_terminal_says_it_will_not_pause() -> None:
    run = subprocess.run(
        [str(ROOT / "demo" / "run-the-night.sh"), "--local", "--view", "--act", "1"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr
    assert "stdin is not a terminal: pauses are off and the live view will close" in run.stderr
