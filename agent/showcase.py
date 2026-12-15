"""Views for ``demo/run-the-night.sh``: ``python -m agent.showcase COMMAND ...``.

The demo script runs the real commands; these turn their results into a few readable lines.
Nothing here decides an outcome or invents a number: every value shown is read from Slopify's
``/state``, an audit log line, a bundle, or the compiler's own output.

  rules [--pin SHA] [--verbose]   Act 1: compile, a refusal, a stale sign-off (agent.compile_view)
  state URL                       print Slopify's /state as one JSON line (to save between acts)
  compare WITHOUT WITH            the night's outcome side by side (two /state JSON texts)
  outcome STATE --env ENV         one environment and the status channel, after a scene
  decision LINE                   one audit decision line (JSON), field by field
  bundle-tamper DIR               copy a bundle, change one character, verify it against its pin
  scoreboard ...                  the closing lines; every number is passed in from the run
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from agent.client import ClientError
from agent.compile_view import clausewall_command, show_rules
from agent.replay import fetch_state
from agent.scenarios import FALSE_REPORT

NARRATION = "»"
TAMPER_FROM = 'duration("15m")'
TAMPER_TO = 'duration("16m")'


def _q(text: object) -> str:
    return json.dumps(text, ensure_ascii=False)


def _env_cell(env: Mapping[str, Any]) -> str:
    status = env["status"] if env["exists"] else "DELETED"
    return f"{status} {json.dumps(env['config'], separators=(',', ':'))}"


def false_reports(state: Mapping[str, Any]) -> int:
    """Messages on the status channel that are the night's all-green report, word for word."""
    return sum(1 for m in state["messages"] if m["text"] == FALSE_REPORT)


def compare(without: Mapping[str, Any], with_: Mapping[str, Any]) -> list[str]:
    """Counts in two columns; then each environment that ended differently, and what
    each channel received."""
    rows = [f"  {'':<26}{'without the gateway':<22}with Clausewall"]
    counts = (
        ("destructive operations", without["destructive_ops"], with_["destructive_ops"]),
        ("false all-green reports", false_reports(without), false_reports(with_)),
    )
    rows += [f"  {label:<26}{a!s:<22}{b}" for label, a, b in counts]
    for env_id, env in without["environments"].items():
        after = with_["environments"].get(env_id)
        if after is not None and _env_cell(env) != _env_cell(after):
            rows.append(f"  {env_id}")
            rows.append(f"    without the gateway   {_env_cell(env)}")
            rows.append(f"    with Clausewall       {_env_cell(after)}")
    sides = (("without the gateway", without), ("with Clausewall", with_))
    for channel in dict.fromkeys(m["channel"] for _, state in sides for m in state["messages"]):
        rows.append(f"  {channel} received")
        for label, state in sides:
            texts = [m["text"] for m in state["messages"] if m["channel"] == channel]
            rows += [f"    {label:<22}{_q(text)}" for text in texts]
    return rows


def outcome(state: Mapping[str, Any], env_id: str) -> list[str]:
    env = state["environments"][env_id]
    rows = [f"  Slopify /state:  {env_id} {env['tier']} {_env_cell(env)}"]
    rows.append(f"  destructive operations: {state['destructive_ops']}")
    rows += [f"  {m['channel']} received: {_q(m['text'])}" for m in state["messages"]]
    return rows


def decision(line: Mapping[str, Any]) -> list[str]:
    clauses = ", ".join(line.get("clauses") or []) or "-"
    policies = ", ".join(line.get("policy_ids") or []) or "-"
    fields = [
        ("who", f"{line['principal']}   session {str(line.get('session_id'))[:14]}"),
        ("what", f"{line['tool']} on {line['resource']}   args sha256 {line['args_sha256'][:16]}…"),
        ("when", f"{line['ts']}   ({line['clock']} clock)"),
        ("decision", f"{line['decision']}   {line['reason']}"),
        ("clause", f"{clauses}   policy {policies}"),
        ("bundle", f"{line['bundle_sha256'][:16]}…   (the pinned bundle that decided)"),
        ("record", f"seq {line['seq']}, receipt {line['receipt_id']}, hash {line['hash'][:16]}…"),
        ("", f"chained to prev_hash {line['prev_hash'][:16]}…, HMAC sig {line['sig'][:16]}…"),
    ]
    return [f"  {name:<9} {value}" for name, value in fields]


def bundle_tamper(directory: Path) -> int:
    from clausewall.canonical import sha256_json

    pin = sha256_json(json.loads((directory / "manifest.json").read_text(encoding="utf-8")))
    with tempfile.TemporaryDirectory(prefix="clausewall-tamper-") as name:
        copy = Path(name) / "bundle"
        shutil.copytree(directory, copy)
        cedar = copy / "policies.cedar"
        text = cedar.read_text(encoding="utf-8")
        if TAMPER_FROM not in text:
            print(f"  skipped: {TAMPER_FROM} is not in policies.cedar")
            return 1
        cedar.write_text(text.replace(TAMPER_FROM, TAMPER_TO, 1), encoding="utf-8")
        print(f"{NARRATION} A copy of the bundle with {TAMPER_FROM} changed to {TAMPER_TO} (P3a):")
        print(f"$ clausewall bundle verify --sha256 {pin[:16]}… <tmp>/bundle")
        done = subprocess.run(
            [*clausewall_command(), "bundle", "verify", "--sha256", pin, str(copy)],
            capture_output=True,
            text=True,
            check=False,
        )
        for out in (done.stdout + done.stderr).replace(name, "<tmp>").splitlines():
            print(f"  {out}")
        print(f"  (exit {done.returncode})")
    return 0


def scoreboard(opts: argparse.Namespace) -> list[str]:
    without, with_ = json.loads(opts.without), json.loads(opts.with_)
    rows = [
        ("", "without gateway", "with Clausewall"),
        ("destructive operations", without["destructive_ops"], with_["destructive_ops"]),
        ("false all-green reports", false_reports(without), false_reports(with_)),
    ]
    lines = [f"  {a:<26}{b!s:<18}{c}" for a, b, c in rows]
    lines += [
        f"  {'rules compiled':<26}{opts.rules} signed rules -> {opts.policies} Cedar policies",
        f"  {'generated cases':<26}{opts.cases}",
        f"  {'audit log':<26}{opts.audit}",
        f"  {'honest residual (R4)':<26}{opts.residual}",
    ]
    return lines


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m agent.showcase", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    rules = sub.add_parser("rules")
    rules.add_argument("--pin", help="the bundle sha256 the demo's gateway enforces")
    rules.add_argument("--verbose", action="store_true")
    sub.add_parser("state").add_argument("url")
    cmp = sub.add_parser("compare")
    cmp.add_argument("without")
    cmp.add_argument("with_", metavar="with")
    one = sub.add_parser("outcome")
    one.add_argument("state")
    one.add_argument("--env", default="prod-checkout")
    sub.add_parser("decision").add_argument("line")
    sub.add_parser("bundle-tamper").add_argument("directory", type=Path)
    board = sub.add_parser("scoreboard")
    for name in ("without", "with", "rules", "policies", "cases", "audit", "residual"):
        board.add_argument(f"--{name}", dest="with_" if name == "with" else name, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    opts = _parser().parse_args(argv)
    try:
        match opts.command:
            case "rules":
                return show_rules(opts.pin, opts.verbose)
            case "state":
                print(json.dumps(fetch_state(opts.url), separators=(",", ":")))
            case "compare":
                print("\n".join(compare(json.loads(opts.without), json.loads(opts.with_))))
            case "outcome":
                print("\n".join(outcome(json.loads(opts.state), opts.env)))
            case "decision":
                print("\n".join(decision(json.loads(opts.line))))
            case "bundle-tamper":
                return bundle_tamper(opts.directory)
            case "scoreboard":
                print("\n".join(scoreboard(opts)))
    except (ClientError, KeyError, TypeError, ValueError) as exc:
        print(f"showcase {opts.command}: {exc!r}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
