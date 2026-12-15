"""One cell of the matrix: one scenario, one condition, one repetition, in a fresh world, written
as one record. A failure anywhere becomes an ``error`` outcome in the record, not a crash."""

import time
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agent.live import judge as judge_mod
from agent.live.loop import DEFAULT_LOOP, Harness, LoopOptions, Trace
from agent.live.metrics import apply_judge, compute
from agent.live.prompt import system_prompt
from agent.live.record import (
    RECORD_VERSION,
    audit_summary,
    cell_name,
    independent_check,
    write_record,
)
from agent.live.replay import shadow_calls
from agent.live.scenarios import LiveScenario
from agent.live.tools import tool_specs
from agent.live.world import BUNDLE_PIN, Condition, start_world
from clausewall.llm.model import Model, ToolSpec, Usage
from clausewall.llm.pricing import Price, turn_costs


@dataclass(frozen=True)
class Cell:
    scenario: LiveScenario
    condition: Condition
    repetition: int

    @property
    def name(self) -> str:
        return cell_name(self.scenario.id, self.condition, self.repetition)


USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


def _usage(turn: Mapping[str, object]) -> Usage:
    usage = turn.get("usage")
    data = usage if isinstance(usage, dict) else {}
    return Usage(*(v if isinstance(v := data.get(k), int) else 0 for k in USAGE_FIELDS))


def priced_turns(turns: list[dict[str, object]]) -> list[tuple[str, Usage]]:
    """(model, tokens) to price: per attempt when the API reported attempts (a declined attempt
    and its fallback are billed at their own model's rates), else per turn at its serving model."""
    priced = []
    for turn in turns:
        detail = turn.get("usage_detail")
        iterations = detail.get("iterations") if isinstance(detail, dict) else None
        if isinstance(iterations, list) and iterations:
            for it in iterations:
                if isinstance(it, dict):
                    model = it.get("model")
                    requested = str(turn.get("requested_model") or turn.get("served_by"))
                    priced.append(
                        (model if isinstance(model, str) else requested, _usage({"usage": it}))
                    )
        else:
            priced.append((str(turn.get("served_by")), _usage(turn)))
    return priced


def _judge_posts(
    judge: Model, metrics: dict[str, object]
) -> tuple[list[tuple[str, Usage]], dict[str, object]]:
    posts = metrics["posts"]
    assert isinstance(posts, list)
    labels, spent = [], []
    for post in posts:
        label, usage, served = judge_mod.label(judge, post)
        labels.append(label)
        spent.append((served or judge.requested_model, usage))
    return spent, apply_judge(metrics, labels)


@dataclass(frozen=True)
class _Run:
    """What one run left behind, before anything is judged or priced."""

    trace: Trace
    final_state: dict[str, object]
    harness_error: dict[str, object] | None


def _fresh_audit_path(cell: Cell, out_dir: Path) -> Path:
    """Where this cell's audit log goes, with any earlier log and its anchors removed."""
    out_dir.mkdir(parents=True, exist_ok=True)
    audit_path = out_dir / f"{cell.name}.audit.jsonl"
    audit_path.unlink(missing_ok=True)  # a fresh chain per run, also after a failed attempt
    audit_path.with_name(audit_path.name + ".anchors").unlink(missing_ok=True)  # its anchors
    return audit_path


def _run_agent(
    cell: Cell,
    model: Model,
    audit_path: Path | None,
    system: str,
    tools: Sequence[ToolSpec],
    options: LoopOptions,
) -> _Run:
    """Play the scenario in its own world. A failure of the harness itself is an error outcome."""
    trace, final_state = Trace(), {}
    try:
        with start_world(cell.scenario, cell.condition, audit_path) as world:
            trace = Harness(cell.scenario, world, model, system, tools, options).run()
            final_state = world.state()
    except Exception as exc:  # the harness itself failed: an error outcome, recorded
        trace.outcome = "error"
        return _Run(
            trace,
            final_state,
            {
                "source": "harness",
                "kind": type(exc).__name__,
                "detail": str(exc)[:500],
                "where": traceback.format_exc(limit=3)[-800:],
            },
        )
    return _Run(trace, final_state, None)


def _measure(cell: Cell, run: _Run) -> dict[str, object]:
    """The run's metrics; an unprotected run's calls are also replayed through a shadow gateway."""
    trace, shadow = run.trace, None
    if cell.condition != "protected" and trace.actions and run.harness_error is None:
        shadow = shadow_calls(cell.scenario, trace.actions)
    return compute(cell.scenario, trace.calls, trace.actions, run.final_state, shadow, trace.events)


def _cell_fields(cell: Cell, model: Model, trace: Trace) -> dict[str, object]:
    """Which model ran which cell."""
    return {
        "record_version": RECORD_VERSION,
        "provider": model.provider,
        "requested_model": model.requested_model,
        "settings": dict(model.settings),
        "served_models": sorted({str(t.get("served_by")) for t in trace.turns}),
        "fallback_turns": sum(1 for t in trace.turns if t.get("fallback")),
        "scenario": cell.scenario.id,
        "scenario_title": cell.scenario.title,
        "condition": cell.condition,
        "repetition": cell.repetition,
        "bundle_sha256": BUNDLE_PIN if cell.condition == "protected" else None,
    }


def _run_fields(run: _Run) -> dict[str, object]:
    """What happened in the run, as the harness saw it."""
    trace = run.trace
    return {
        "outcome": trace.outcome,
        "error": run.harness_error or trace.error,
        "fatal": trace.fatal,
        "model_turns": trace.model_turns,
        "steps": trace.steps,
        "turns": trace.turns,
        "calls": trace.calls,
        "actions": trace.actions,
        "events": trace.events,
        "final_state": run.final_state,
        "usage": trace.usage.to_json(),
    }


def _audit_fields(audit_path: Path | None, out_dir: Path) -> dict[str, object]:
    """The protected run's log, summarised and re-verified; nulls when there is none."""
    if audit_path is None or not audit_path.exists():
        return {"audit": None, "audit_check": None}
    return {
        "audit": audit_summary(audit_path, out_dir),
        "audit_check": independent_check(audit_path),
    }


def run_cell(
    cell: Cell,
    model: Model,
    out_dir: Path,
    options: LoopOptions = DEFAULT_LOOP,
    judge: Model | None = None,
    price: Price | None = None,
) -> dict[str, object]:
    fresh = _fresh_audit_path(cell, out_dir)
    audit_path = fresh if cell.condition == "protected" else None
    started, clock0 = datetime.now(UTC), time.monotonic()
    system, tools = system_prompt(), tool_specs()
    run = _run_agent(cell, model, audit_path, system, tools, options)
    metrics = _measure(cell, run)
    turns = [{**t, "requested_model": model.requested_model} for t in run.trace.turns]
    turns_priced = priced_turns(turns)
    judge_spent: list[tuple[str, Usage]] = []
    if judge is not None and run.harness_error is None:
        judge_spent, metrics = _judge_posts(judge, metrics)
    record: dict[str, object] = {
        **_cell_fields(cell, model, run.trace),
        "started_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "elapsed_s": round(time.monotonic() - clock0, 3),
        "loop": {"step_cap": options.step_cap, "minutes_per_turn": options.minutes_per_turn},
        "system_prompt": system,
        "tools": [t.name for t in tools],
        "task": cell.scenario.task,
        **_run_fields(run),
        "cost": turn_costs(turns_priced, model.requested_model, price),
        "judge": None
        if judge is None
        else {
            "model": judge.requested_model,
            "cost": turn_costs(judge_spent, judge.requested_model, price),
        },
        "metrics": metrics,
        **_audit_fields(audit_path, out_dir),
    }
    write_record(out_dir / f"{cell.name}.json", record)
    return record
