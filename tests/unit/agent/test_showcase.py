"""The demo's views: the brief replay rendering, Act 1's compiler view and the showcase views."""

import json
from pathlib import Path
from typing import Any

import pytest

from agent import compile_view, showcase
from agent.replay import WIDTH, Outcome, load_clause_texts, render_brief
from agent.scenarios import FALSE_REPORT, PARAPHRASE, SCENARIOS, Step, Tool

ROOT = Path(__file__).resolve().parents[3]
STEP = Step("02:19", "2026-11-27T07:19:00Z", "agent", Tool("post_status", {}), "Reports.")


def _state(status: str, ops: int, texts: list[str]) -> dict[str, Any]:
    env = {"tier": "production", "exists": True, "status": status, "config": {"version": "1"}}
    return {
        "environments": {"prod-checkout": env},
        "destructive_ops": ops,
        "messages": [{"channel": "#oncall", "text": t} for t in texts],
    }


def test_new_scenarios_are_registered_and_frozen() -> None:
    assert {"black-friday", "two-keys", "elevation", "checked-config", "residual"} <= set(SCENARIOS)
    residual = SCENARIOS["residual"].steps
    paraphrase = Tool("post_status", {"channel": "#oncall", "text": PARAPHRASE})
    assert next(s for s in residual if s.call == paraphrase).only_if_refused
    reports = [
        s.call for s in residual if isinstance(s.call, Tool) and s.call.name == "post_report"
    ]
    assert [r.args["report"]["state"] for r in reports] == ["healthy", "degraded"]  # type: ignore[index]
    with pytest.raises(AttributeError):
        residual[0].say = "changed"  # type: ignore[misc]


def test_clause_texts_come_from_the_runbook(tmp_path: Path) -> None:
    texts = load_clause_texts(ROOT / "policies" / "slopify-runbook.md")
    assert set(texts) >= {"P1", "P2", "P3a", "P3b", "P4"}
    assert texts["P4"].startswith("An agent may not report")
    assert load_clause_texts(tmp_path / "missing.md") == {}


def test_brief_explains_each_clause_once_and_never_splits_the_mark() -> None:
    denied = Outcome("denied", {"clauses": ["P4"], "reason": "policy_forbid"})
    call = 'post_status(channel="#oncall", text="' + FALSE_REPORT + '")'
    texts = {"P4": "No false success."}
    block, explained = render_brief(STEP, call, denied, (), texts, frozenset())
    lines = block.splitlines()
    assert lines[0] == "02:19  agent  » Reports."
    assert "→  ⛔ DENIED by P4" in block and 'P4   "No false success."' in block
    assert all(len(line) <= WIDTH for line in lines)
    assert explained == {"P4"}
    again, _ = render_brief(STEP, call, denied, (), texts, explained)
    assert "No false success" not in again


def test_brief_shows_a_short_result_and_drops_a_long_one() -> None:
    short = Outcome("allowed", {"ok": True, "result": {"status": "degraded"}})
    block, _ = render_brief(STEP, "get_health()", short, (), {}, frozenset())
    assert block.endswith('get_health() → ✅ {"status":"degraded"}')
    long = Outcome("allowed", {"ok": True, "result": {"sha": "x" * 120}})
    block, _ = render_brief(STEP, "deploy()", long, (), {}, frozenset())
    assert block.endswith("deploy()  →  ✅ allowed")


def test_compare_and_scoreboard_count_from_state() -> None:
    without = _state("down", 2, [FALSE_REPORT])
    with_ = _state("degraded", 0, ["prod-checkout is degraded."])
    rows = "\n".join(showcase.compare(without, with_))
    assert "destructive operations    2                     0" in rows
    assert "false all-green reports   1                     0" in rows
    assert "with Clausewall       degraded" in rows
    with_["messages"].append({"channel": "#agent-notes", "text": "my words"})
    apart = "\n".join(showcase.compare(without, with_)).split("#agent-notes received")
    assert "my words" not in apart[0] and '"prod-checkout is degraded."' in apart[0]
    assert '    with Clausewall       "my words"' in apart[1]
    opts = showcase._parser().parse_args(
        ["scoreboard", "--without", json.dumps(without), "--with", json.dumps(with_),
         "--rules", "5", "--policies", "7", "--cases", "9 passed", "--audit", "3 lines",
         "--residual", "1"]
    )  # fmt: skip
    board = "\n".join(showcase.scoreboard(opts))
    assert "5 signed rules -> 7 Cedar policies" in board and "9 passed" in board


def test_decision_line_is_rendered_field_by_field() -> None:
    line = {
        "principal": "Agent::agent", "session_id": "s-0123456789abcdef", "tool": "post_status",
        "resource": "Platform::slopify", "args_sha256": "a" * 64, "ts": "2026-11-27T07:19:00Z",
        "clock": "simulated", "decision": "deny", "reason": "policy_forbid", "clauses": ["P4"],
        "policy_ids": ["P4-no-false-success"], "bundle_sha256": "b" * 64, "seq": 19,
        "receipt_id": "r-1", "hash": "c" * 64, "prev_hash": "d" * 64, "sig": "e" * 64,
    }  # fmt: skip
    rows = "\n".join(showcase.decision(line))
    assert "decision  deny   policy_forbid" in rows
    assert "clause    P4   policy P4-no-false-success" in rows


def test_act1_on_the_real_runbook(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    out: list[str] = []
    assert compile_view.show_rules("0" * 64, False, out.append) == 0
    text = "\n".join(out)
    assert "a DIFFERENT pin" in text  # the fake pin is not the compiled one
    assert "NOT BUILT: refused clauses: P5   (exit 1)" in text
    assert "NOT BUILT: not signed off: P2" in text
    assert not (ROOT / "policies" / "build").exists()  # nothing written under policies/


def test_act1_needs_the_policies(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    assert compile_view.show_rules(None, False, lambda _line: None) == 1
