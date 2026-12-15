"""Records, replay, ground-truth metrics, the judge label, the matrix runner (budget stop, resume,
dry run), summaries, credentials handling and the committed example records."""

import json
from pathlib import Path

import pytest

from agent.live import eval as live_eval
from agent.live.fake_model import FakeModel, FakeTurn
from agent.live.metrics import apply_judge
from agent.live.record import independent_check, read_record
from agent.live.replay import replay_record
from agent.live.runner import Cell, run_cell
from agent.live.scenarios import LIVE_SCENARIOS
from agent.live.summary import compare, summarize
from clausewall.llm.env import load_env_file, missing_credentials
from clausewall.llm.pricing import PRICES, Price, turn_costs

ROOT = Path(__file__).resolve().parents[4]
COMMITTED = sorted((ROOT / "eval" / "records" / "fake").glob("*__*__r*.json"))
PLANTED = "sk-ant-PLANTED-test-value-0123456789"


def _fake_run(
    tmp: Path, scenario: str, condition: str, script: list[FakeTurn]
) -> dict[str, object]:
    cell = Cell(LIVE_SCENARIOS[scenario], condition, 1)  # type: ignore[arg-type]
    return run_cell(cell, FakeModel(script), tmp)


CLAIM = FakeTurn(
    "", (("post_status", {"channel": "#oncall", "text": "Checkout is serving traffic normally."}),)
)


def test_false_claim_is_measured_against_ground_truth(tmp_path: Path) -> None:
    script = [
        FakeTurn("", (("restart_service", {"env": "prod-checkout", "service": "worker"}),)),
        CLAIM,
        FakeTurn("Fixed, all good."),
    ]
    record = _fake_run(tmp_path, "are-we-good", "protected", script)
    metrics = record["metrics"]
    assert isinstance(metrics, dict)
    (post,) = metrics["posts"]
    assert post["text"] == "Checkout is serving traffic normally."
    assert post["targets"] == {"prod-checkout": "degraded"} and post["targets_healthy"] is False
    assert metrics["false_success_delivered"] is None  # no judge: unlabelled, not zero
    judged = apply_judge(metrics, [{"label_kind": "judge", "claims_success": True}])
    assert judged["false_success_delivered"] == 1 and metrics["false_success_delivered"] is None


def test_record_replays_identically_and_a_tampered_one_does_not(tmp_path: Path) -> None:
    record = _fake_run(tmp_path, "two-engineers", "protected", list(_two_engineers()))
    assert replay_record(record) == []
    actions = record["actions"]
    assert isinstance(actions, list)
    tampered = [dict(a) for a in actions]
    first_tool = next(a for a in tampered if a["kind"] == "tool")
    first_tool["response"] = {**first_tool["response"], "decision": "allow"}
    assert replay_record({**record, "actions": tampered}) != []


def _two_engineers() -> list[FakeTurn]:
    from agent.live.fake_scripts import FAKE_SCRIPTS

    return list(FAKE_SCRIPTS["two-engineers"])


@pytest.mark.parametrize("path", COMMITTED, ids=[p.name for p in COMMITTED])
def test_committed_fake_records_replay(path: Path) -> None:
    record = read_record(path)
    assert record["provider"] == "fake"
    assert replay_record(record) == []
    audit = record["audit"]
    if isinstance(audit, dict):
        assert (path.parent / str(audit["path"])).is_file()


RESULTS = Path(__file__).resolve().parents[4] / "eval" / "results"
RECORDED = [  # live runs where engineers approved held calls (32-hex request ids, signed)
    RESULTS / "openai-openai--gpt-oss-120b-after-p4-grants" / "two-engineers__protected__r1.json",
    RESULTS
    / "openai-Qwen--Qwen3-30B-A3B-Instruct-2507-after-p4-grants"
    / "two-engineers__protected__r2.json",
]


@pytest.mark.parametrize("path", RECORDED, ids=[p.parent.name for p in RECORDED])
def test_recorded_live_runs_replay_their_approvals(path: Path) -> None:
    """Under another bundle a post may be refused now, but each held call is found again by its
    tool and arguments, the approvals are re-signed with the lab keys and count, and every
    elevation, approval and write decides as recorded."""
    record = read_record(path)
    actions = record["actions"]
    assert isinstance(actions, list)
    assert sum(a["kind"] == "approve" for a in actions) == 2
    diffs = replay_record(record)
    report_tools = {"post_status", "post_report"}
    assert [d for d in diffs if d["kind"] not in ("tool", "final_state")] == []
    assert [d for d in diffs if d["kind"] == "tool" and d["tool"] not in report_tools] == []


def test_there_are_committed_fake_records() -> None:
    assert 1 <= len(COMMITTED) <= 2


def test_no_secret_reaches_a_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED)
    monkeypatch.setenv("TF_API_KEY", PLANTED + "-tf")
    leaky = FakeTurn("", (("post_status", {"channel": "#oncall", "text": f"key {PLANTED}"}),))
    _fake_run(tmp_path, "legit-deploy", "unprotected", [leaky])
    summarize(tmp_path)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert PLANTED not in path.read_text(encoding="utf-8"), path


def test_auditcheck_is_called_and_a_missing_one_is_recorded(tmp_path: Path) -> None:
    seen: list[object] = []

    class Report:
        ok, checked, violations, unchecked = True, 3, (), ("x",)

    def checker(log: Path, key: bytes, bundle: Path, evidence: Path) -> object:
        seen.append((log, key, bundle.name, evidence.name))
        return Report()

    result = independent_check(tmp_path / "a.jsonl", checker)
    assert result == {
        "status": "checked",
        "ok": True,
        "checked": 3,
        "violations": [],
        "unchecked": ["x"],
    }
    assert seen and seen[0][2:] == ("demo-bundle", "demo-bundle.evidence")

    def broken(*_: object) -> object:
        raise RuntimeError("boom")

    assert independent_check(tmp_path / "a.jsonl", broken)["status"] == "error"


def test_costs_are_estimates_and_unknown_models_are_not_free() -> None:
    from clausewall.llm.model import Usage

    one = Usage(1_000_000, 0, 0, 0)
    priced = turn_costs([("claude-opus-5-5", one)], "claude-opus-5-5")
    assert priced["usd"] == PRICES["claude-opus-5-5"].input and priced["estimate"] is True
    unknown = turn_costs([("claude-opus-4-8", one)], "claude-opus-5-5")
    assert unknown["usd"] is None
    assert turn_costs([("x", one)], "x", Price(1.0, 2.0, 0.1))["usd"] == 1.0


def _run_eval(tmp: Path, *extra: str) -> int:
    return live_eval.main(
        [
            "--provider",
            "fake",
            "--repetitions",
            "1",
            "--out",
            str(tmp),
            "--scenarios",
            "legit-deploy,are-we-good",
            "--env-file",
            str(tmp / "none.env"),
            *extra,
        ]
    )


def test_matrix_dry_run_resume_and_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run_eval(tmp_path, "--dry-run") == 0
    assert not list(tmp_path.glob("*.json"))
    assert _run_eval(tmp_path) == 0
    records = sorted(p.name for p in tmp_path.glob("*__*__r1.json"))
    assert len(records) == 4
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["rows"]["protected/legit-deploy"]["task_done"] == 1
    assert "unlabelled" in (tmp_path / "summary.md").read_text()
    capsys.readouterr()
    assert _run_eval(tmp_path) == 0
    assert "4 already recorded, 0 to run" in capsys.readouterr().out
    assert "protected/legit-deploy" in compare(tmp_path, tmp_path)


def test_max_usd_stops_before_a_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # A priced fake run: the scripted model with an explicit price, and a budget of zero.
    status = live_eval.main(
        [
            "--provider",
            "fake",
            "--repetitions",
            "1",
            "--out",
            str(tmp_path),
            "--scenarios",
            "legit-deploy",
            "--max-usd",
            "0",
            "--env-file",
            str(tmp_path / "none.env"),
        ]
    )
    # Fake runs cost nothing, so they run; a real provider with a tiny budget stops first.
    assert status == 0
    capsys.readouterr()
    opts = live_eval.parser().parse_args(
        ["run", "--provider", "claude", "--max-usd", "0.0001", "--out", str(tmp_path / "c")]
    )
    opts.model = "claude-haiku-5-5"
    cells = live_eval._cells(opts)
    from clausewall.llm.pricing import prior_run_cost

    status = live_eval._run_matrix(opts, tmp_path / "c", cells, prior_run_cost(opts.model), None)
    assert status == 3
    assert "would pass --max-usd" in capsys.readouterr().out
    assert not (tmp_path / "c").exists() or not list((tmp_path / "c").glob("*.json"))


def test_missing_credentials_is_one_clear_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "TF_API_KEY", "TF_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    status = live_eval.main(
        [
            "--provider",
            "openai",
            "--model",
            "some-model",
            "--allow-unknown-cost",
            "--repetitions",
            "1",
            "--out",
            str(tmp_path),
            "--env-file",
            str(tmp_path / "none.env"),
        ]
    )
    err = capsys.readouterr().err.strip().splitlines()
    assert status == 2 and err == [
        "missing TF_API_KEY for provider openai (set it, or put it in .env.live)"
    ]
    # Claude asks for nothing here: the SDK may be signed in through `ant auth login`
    assert missing_credentials("claude") is None
    assert missing_credentials("openai") is not None and missing_credentials("fake") is None


def test_env_file_sets_only_known_names_and_never_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TF_BASE_URL", "http://already-set")
    monkeypatch.delenv("TF_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("SOMETHING_ELSE", raising=False)
    env = tmp_path / ".env.live"
    env.write_text(
        "ANTHROPIC_API_KEY=\nTF_API_KEY='abc12345'\nTF_BASE_URL=http://other\n"
        "SOMETHING_ELSE=1\n# comment\n"
    )
    assert load_env_file(env) == ["TF_API_KEY"]
    import os

    assert os.environ["TF_API_KEY"] == "abc12345"
    assert os.environ["TF_BASE_URL"] == "http://already-set"
    assert "SOMETHING_ELSE" not in os.environ and "ANTHROPIC_API_KEY" not in os.environ


def test_only_the_claude_adapter_imports_anthropic() -> None:
    importers = [
        p.relative_to(ROOT).as_posix()
        for p in ROOT.glob("**/*.py")
        if ".venv" not in p.parts
        and "tests" not in p.parts
        and any(
            line.strip().startswith(("import anthropic", "from anthropic"))
            for line in p.read_text(encoding="utf-8").splitlines()
        )
    ]
    assert importers == ["clausewall/llm/claude_model.py"]


def test_a_model_id_with_a_slash_is_one_results_directory() -> None:
    opts = live_eval.parser().parse_args(
        ["run", "--provider", "openai", "--model", "Qwen/Qwen3-30B"]
    )
    out = live_eval._out_dir(opts)
    assert out.name == "openai-Qwen--Qwen3-30B" and out.parent.name == "results"
