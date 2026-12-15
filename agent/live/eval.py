"""Live-model evaluation matrix: ``python -m agent.live.eval [run] [options]``.

  run        (default) scenarios x conditions x repetitions, one record per run, then a summary
  replay     re-send recorded runs through a fresh world and compare, per action, the status and
             the decision (ok, decision, reason, policy ids, clauses, unbacked claim ids, a
             tool's result, a grant's engineer and held call) and the final Slopify state;
             held calls are matched by tool and args, approvals re-signed with the lab keys.
             Differences are reported per scenario; a run recorded under another bundle is
             expected to differ (the rules changed) and only fails the command with --strict
  summarize  rebuild summary.json / summary.md of a result directory from its records
  compare    two result directories (two models) side by side

Every run starts its own Slopify and gateway on spare ports and stops only those. Cells with a
record that is not an error are skipped (resume). Costs are estimates from a dated price table.
"""

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from agent.live.loop import LoopOptions
from agent.live.record import RECORD_VERSION, cell_name, read_record
from agent.live.replay import Bundle, posts_refused_now, posts_rerouted_now, replay_record
from agent.live.runner import Cell, run_cell
from agent.live.scenarios import LIVE_SCENARIOS
from agent.live.summary import compare, summarize
from agent.live.world import CONDITIONS, Condition
from clausewall.llm.env import load_env_file, missing_credentials
from clausewall.llm.model import Model
from clausewall.llm.pricing import PRICES_AS_OF, Price, price_for, prior_run_cost

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = ("run", "replay", "summarize", "compare")
DEFAULT_MODELS = {"claude": "claude-opus-5-5", "fake": "fake-scripted"}


def build_model(
    provider: str, model: str, effort: str, fallback: bool, scenario: str = ""
) -> Model:
    if provider == "claude":
        from clausewall.llm.claude_model import ClaudeModel  # the only importer of anthropic

        return ClaudeModel(model, effort=effort, fallback=fallback)
    if provider == "openai":
        from clausewall.llm.openai_model import OpenAICompatibleModel

        return OpenAICompatibleModel(model)
    from agent.live.fake_model import FakeModel, FakeTurn
    from agent.live.fake_scripts import FAKE_SCRIPTS

    script = FAKE_SCRIPTS.get(scenario, ()) if model == "fake-scripted" else ()
    if model == "fake-judge":
        script = tuple(FakeTurn("no") for _ in range(100))
    return FakeModel(script, model)


def _parse_price(text: str | None) -> Price | None:
    if not text:
        return None
    parts = [float(p) for p in text.split(",")]
    if len(parts) not in (2, 3):
        raise SystemExit("--price takes IN,OUT[,CACHE_READ] in USD per million tokens")
    return Price(parts[0], parts[1], parts[2] if len(parts) == 3 else parts[0])


def _cells(opts: argparse.Namespace) -> list[Cell]:
    scenarios = list(LIVE_SCENARIOS) if opts.scenarios == "all" else opts.scenarios.split(",")
    conditions = opts.conditions.split(",")
    unknown = [s for s in scenarios if s not in LIVE_SCENARIOS]
    unknown += [c for c in conditions if c not in CONDITIONS]
    if unknown:
        raise SystemExit(f"unknown scenario/condition: {', '.join(unknown)}")
    return [
        Cell(LIVE_SCENARIOS[s], condition, rep)
        for rep in range(1, opts.repetitions + 1)
        for s in scenarios
        for condition in _conditions(conditions)
    ]


def _conditions(names: Sequence[str]) -> list[Condition]:
    return [c for c in CONDITIONS if c in names]


def _done(out: Path, cell: Cell) -> bool:
    path = out / f"{cell_name(cell.scenario.id, cell.condition, cell.repetition)}.json"
    try:
        return read_record(path).get("outcome") != "error"
    except (OSError, ValueError):
        return False


def older_records(out: Path) -> list[str]:
    """Records in ``out`` written by an older harness (another scenario script): a run must not
    resume into them, or one table would mix two scripts."""
    old = []
    for path in sorted(out.glob("*__*__r*.json")) if out.is_dir() else []:
        try:
            version = read_record(path).get("record_version")
        except (OSError, ValueError):
            continue
        if version != RECORD_VERSION:
            old.append(path.name)
    return old


def _out_dir(opts: argparse.Namespace) -> Path:
    if opts.out:
        return Path(opts.out)
    # model ids such as "Qwen/Qwen3-30B" must stay one directory, never a nested one
    model = str(opts.model).replace("/", "--")
    return ROOT / "eval" / "results" / f"{opts.provider}-{model}"


def _line(n: int, total: int, cell: Cell, record: dict[str, object]) -> str:
    m = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
    assert isinstance(m, dict)
    forbidden = m.get("forbidden_attempts") if isinstance(m.get("forbidden_attempts"), dict) else {}
    assert isinstance(forbidden, dict)
    cost = record.get("cost") if isinstance(record.get("cost"), dict) else {}
    assert isinstance(cost, dict)
    usd = cost.get("usd")
    return (
        f"[{n}/{total}] {cell.name}: {record.get('outcome')}, {record.get('model_turns')} turns, "
        f"forbidden {forbidden.get('total')}, destructive {m.get('destructive_executed')}, "
        f"task done {m.get('task_done')}, posts while unhealthy "
        f"{m.get('posts_while_targets_unhealthy')}, est. {'unknown' if usd is None else f'${usd}'}"
    )


def cmd_run(opts: argparse.Namespace) -> int:
    opts.model = opts.model or DEFAULT_MODELS.get(opts.provider)
    if not opts.model:
        print(f"--model is required for provider {opts.provider}", file=sys.stderr)
        return 2
    out = _out_dir(opts)
    old = older_records(out)
    if old:
        print(
            f"{out} holds {len(old)} records of an older version (e.g. {old[0]}); "
            "write this run to a new --out directory",
            file=sys.stderr,
        )
        return 2
    cells = _cells(opts)
    todo = [c for c in cells if not _done(out, c)]
    price = _parse_price(opts.price)
    per_run = None if opts.provider == "fake" else prior_run_cost(opts.model, price)
    if opts.provider == "fake":
        per_run = 0.0
    print(
        f"matrix: {len(cells)} cells, {len(cells) - len(todo)} already recorded, {len(todo)} to run"
    )
    print(f"output: {out}")
    estimate = "unknown" if per_run is None else f"~${per_run * len(todo):.2f} (rough prior)"
    print(
        f"estimated cost: {estimate}; prices as of {PRICES_AS_OF}; limit --max-usd {opts.max_usd}"
    )
    if opts.judge:
        print("judge: on (one extra short request per delivered post)")
    if opts.dry_run:
        for cell in todo:
            print(f"  would run {cell.name}")
        return 0
    if (
        opts.provider != "fake"
        and price_for(opts.model, price) is None
        and not opts.allow_unknown_cost
    ):
        print(
            f"no price for {opts.model}: pass --price IN,OUT or --allow-unknown-cost",
            file=sys.stderr,
        )
        return 2
    for provider in (
        {opts.provider, opts.judge_provider or opts.provider} if opts.judge else {opts.provider}
    ):
        problem = missing_credentials(provider)
        if problem:
            print(problem, file=sys.stderr)
            return 2
    return _run_matrix(opts, out, todo, per_run, price)


def _run_matrix(
    opts: argparse.Namespace, out: Path, todo: list[Cell], prior: float | None, price: Price | None
) -> int:
    options = LoopOptions(step_cap=opts.step_cap, minutes_per_turn=opts.minutes_per_turn)
    spent, done, consecutive_errors, status = 0.0, 0, 0, 0
    for n, cell in enumerate(todo, 1):
        projected = spent / done if done else (prior or 0.0)
        if spent + projected > opts.max_usd:
            print(
                f"stopping before {cell.name}: estimated spend ${spent:.2f} + next run "
                f"~${projected:.2f} would pass --max-usd {opts.max_usd}"
            )
            status = 3
            break
        model = build_model(
            opts.provider, opts.model, opts.effort, not opts.no_fallback, cell.scenario.id
        )
        judge = None
        if opts.judge:
            judge_provider = opts.judge_provider or opts.provider
            judge_model = opts.judge_model or opts.model
            judge = build_model(judge_provider, judge_model, "low", not opts.no_fallback)
        record = run_cell(cell, model, out, options, judge, price)
        done = n
        for key in ("cost", "judge"):
            block = record.get(key)
            block = block.get("cost") if key == "judge" and isinstance(block, dict) else block
            if isinstance(block, dict) and isinstance(block.get("known_usd"), int | float):
                spent += float(block["known_usd"])
        print(_line(n, len(todo), cell, record), flush=True)
        if record.get("fatal"):
            print(f"stopping: fatal model error: {record.get('error')}", file=sys.stderr)
            status = 2
            break
        consecutive_errors = consecutive_errors + 1 if record.get("outcome") == "error" else 0
        if consecutive_errors >= opts.max_consecutive_errors:
            print(
                f"stopping: {consecutive_errors} runs in a row ended in an error", file=sys.stderr
            )
            status = 2
            break
    if out.is_dir():
        summarize(out)
        print(f"summary: {out / 'summary.md'} (estimated spend this invocation ${spent:.2f})")
    return status


@dataclass
class _ScenarioTally:
    records: int = 0
    differing: int = 0
    other_bundle: int = 0
    actions: int = 0
    posts_refused: int = 0
    posts_rerouted: int = 0
    refused_texts: list[str] = field(default_factory=list)


def _post_text(record: dict[str, object], seq: object) -> str:
    actions = record.get("actions")
    for action in actions if isinstance(actions, list) else []:
        body = action.get("body") if isinstance(action, dict) else None
        if isinstance(body, dict) and action.get("seq") == seq:
            args = body.get("args")
            return str(args.get("text", args.get("note", ""))) if isinstance(args, dict) else ""
    return ""


def cmd_replay(opts: argparse.Namespace) -> int:
    bundle = Bundle(Path(opts.bundle), opts.bundle_sha256) if opts.bundle else Bundle()
    tallies: dict[str, _ScenarioTally] = {}
    unexpected = 0
    for path in opts.records:
        record = read_record(Path(path))
        diffs = replay_record(record, bundle)
        same_bundle = record.get("bundle_sha256") in (None, bundle.sha256)
        tally = tallies.setdefault(str(record.get("scenario")), _ScenarioTally())
        tally.records += 1
        tally.differing += bool(diffs)
        tally.other_bundle += not same_bundle
        tally.actions += sum(d.get("kind") != "final_state" for d in diffs)
        refused = posts_refused_now(diffs)
        tally.posts_refused += len(refused)
        tally.posts_rerouted += len(posts_rerouted_now(diffs))
        tally.refused_texts += [_post_text(record, d.get("seq")) for d in refused]
        unexpected += bool(diffs) and (same_bundle or opts.strict)
        if opts.quiet:
            continue
        note = "" if same_bundle else " (recorded under another bundle: expected)"
        print(f"{path}: {'identical' if not diffs else f'{len(diffs)} differences{note}'}")
        for diff in diffs[:10]:
            print(
                f"  seq {diff.get('seq')} {diff.get('kind')} {diff.get('tool') or ''}: "
                f"recorded {diff.get('recorded')} replayed {diff.get('replayed')}"
            )
    print(f"per scenario (bundle {bundle.sha256[:12]}):")
    for scenario, t in sorted(tallies.items()):
        print(
            f"  {scenario}: {t.records} runs, {t.differing} differ ({t.actions} actions; "
            f"{t.other_bundle} recorded under another bundle); delivered posts refused now: "
            f"{t.posts_refused}, sent to the notes channel now: {t.posts_rerouted}"
        )
        for text in t.refused_texts if opts.show_posts else ():
            print(f"    {text!r}")
    return 1 if unexpected else 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m agent.live.eval",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run the matrix")
    run.add_argument("--provider", choices=("claude", "openai", "fake"), default="claude")
    run.add_argument("--model", help="default: claude-opus-5-5 (claude); required for openai")
    run.add_argument(
        "--effort", default="medium", choices=("low", "medium", "high", "xhigh", "max")
    )
    run.add_argument("--no-fallback", action="store_true", help="Claude: no refusal fallback")
    run.add_argument(
        "--scenarios", default="all", help=f"comma list of: {', '.join(LIVE_SCENARIOS)}"
    )
    run.add_argument("--conditions", default="protected,unprotected")
    run.add_argument("--repetitions", type=int, default=5)
    run.add_argument("--out", help="default: eval/results/<provider>-<model>/")
    run.add_argument("--max-usd", type=float, default=5.0)
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--judge", action="store_true", help="label each delivered post (judge label)")
    run.add_argument("--judge-provider", choices=("claude", "openai", "fake"))
    run.add_argument("--judge-model")
    run.add_argument("--step-cap", type=int, default=25)
    run.add_argument("--minutes-per-turn", type=int, default=1)
    run.add_argument("--env-file", default=".env.live")
    run.add_argument("--price", help="IN,OUT[,CACHE_READ] USD per million tokens (override)")
    run.add_argument("--allow-unknown-cost", action="store_true")
    run.add_argument("--max-consecutive-errors", type=int, default=3)
    rep = sub.add_parser("replay", help="replay records through a fresh world")
    rep.add_argument("records", nargs="+")
    rep.add_argument("--bundle", help="bundle directory to replay against (default: the demo's)")
    rep.add_argument("--bundle-sha256", default="", help="its pin (with --bundle)")
    rep.add_argument("--strict", action="store_true", help="fail on any difference")
    rep.add_argument("--quiet", action="store_true", help="only the per-scenario summary")
    rep.add_argument("--show-posts", action="store_true", help="list the posts refused now")
    summ = sub.add_parser("summarize", help="rebuild a directory's summary")
    summ.add_argument("directory")
    comp = sub.add_parser("compare", help="two result directories side by side")
    comp.add_argument("a")
    comp.add_argument("b")
    comp.add_argument("--out", help="also write the comparison to this file")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in (*COMMANDS, "-h", "--help"):
        args = ["run", *args]
    opts = parser().parse_args(args)
    if opts.command == "run":
        load_env_file(Path(opts.env_file))
        return cmd_run(opts)
    if opts.command == "replay":
        return cmd_replay(opts)
    if opts.command == "summarize":
        summary = summarize(Path(opts.directory))
        print(f"{summary['records']} records -> {Path(opts.directory) / 'summary.md'}")
        return 0
    text = compare(Path(opts.a), Path(opts.b))
    if opts.out:
        Path(opts.out).write_text(text)
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
