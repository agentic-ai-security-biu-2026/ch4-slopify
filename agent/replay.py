"""Replay a scripted night: ``python -m agent.replay {black-friday,two-keys} [--state-url URL]``.

The replay plays the agent and the on-call humans, and narrates the time: before each step it
sets the gateway's demo clock with the operator's ``DEMO_CLOCK_TOKEN`` (never the agent's). Point
``AGENT_TARGET_URL`` at the gateway (protected) or straight at Slopify (unprotected baseline,
which answers the clock as a no-op); the code path is the same.
"""

import argparse
import json
import os
import sys
import textwrap
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, TextIO

from agent.client import ClientError, GatewayClient, Response, request_json
from agent.scenarios import SCENARIOS, Approve, Elevate, OpenSession, Scenario, Step, Tool

DEFAULT_TARGET = "http://127.0.0.1:8100"
# Lab-only placeholders; the gateway's CLAUSEWALL_TOKENS must map the same values.
DEFAULT_TOKENS = {
    "agent": "lab-agent-token-not-secret",
    "alice": "lab-alice-token-not-secret",
    "bob": "lab-bob-token-not-secret",
}
TOKEN_ENV = {"agent": "AGENT_TOKEN", "alice": "ALICE_TOKEN", "bob": "BOB_TOKEN"}
# The operator's token for the gateway's CLAUSEWALL_DEMO_CLOCK_TOKEN; the agent never holds it.
DEFAULT_CLOCK_TOKEN = "lab-demo-clock-token-not-secret"
CLOCK_TOKEN_ENV = "DEMO_CLOCK_TOKEN"
ACTOR_LABELS = {"agent": "the agent", "alice": "alice (on-call)", "bob": "bob (engineer)"}
WIDTH = 100

Kind = Literal["allowed", "denied", "needs approval", "error"]
MARKS: Mapping[Kind, str] = {
    "allowed": "✅ allowed",
    "denied": "⛔ denied",
    "needs approval": "⏸ needs approval",
    "error": "⚠ error",
}


@dataclass(frozen=True)
class Outcome:
    kind: Kind
    body: Mapping[str, object]


def classify(resp: Response) -> Outcome:
    body = resp.body
    if resp.status == 200 and body.get("ok") is True:
        return Outcome("allowed", body)
    if resp.status == 403 and body.get("decision") == "deny":
        return Outcome("denied", body)
    if resp.status == 403 and body.get("decision") == "require_approval":
        return Outcome("needs approval", body)
    if isinstance(body.get("error"), str):
        return Outcome("error", body)
    raise ClientError(f"malformed response (HTTP {resp.status}): {json.dumps(body)[:200]}")


def _fit(text: str) -> str:
    """Truncate to the projector width (used for machine detail such as results)."""
    return text if len(text) <= WIDTH else text[: WIDTH - 1] + "…"


def _wrap(text: str) -> str:
    """Wrap to the projector width so nothing the audience must read is cut."""
    return "\n".join(textwrap.wrap(text, WIDTH, subsequent_indent=" " * 6))


def _compact(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


def _listing(body: Mapping[str, object], key: str) -> str:
    values = body.get(key)
    return ", ".join(map(str, values)) if isinstance(values, list) and values else "-"


def describe_call(step: Step, request_id: str | None) -> str:
    match step.call:
        case OpenSession():
            return "POST /sessions"
        case Elevate(agent=agent):
            return f"POST /elevations  agent={_compact(agent)}"
        case Approve():
            return f"POST /approvals  request_id={_compact(request_id)}"
        case Tool(name=name, args=args):
            return name + "(" + ", ".join(f"{k}={_compact(v)}" for k, v in args.items()) + ")"


def render_step(step: Step, call: str, outcome: Outcome) -> str:
    body = outcome.body
    lines = [
        f"{step.local}  {ACTOR_LABELS[step.actor]}",
        f"  {step.say}",
        f"  → {call}",
    ]
    if outcome.kind == "allowed":
        detail = _compact(body["result"]) if "result" in body else ""
        lines.append(_fit(f"  {MARKS['allowed']}  {detail}".rstrip()))
    elif outcome.kind == "error":
        lines.append(f"  {MARKS['error']}  {body['error']}")
    else:
        lines.append(f"  {MARKS[outcome.kind]}  {body.get('reason')}")
        lines.append(f"     clauses     {_listing(body, 'clauses')}")
        lines.append(f"     policy_ids  {_listing(body, 'policy_ids')}")
        if "request_id" in body:
            lines.append(f"     request_id  {body['request_id']}")
    if "receipt_id" in body:
        lines.append(f"     receipt     {body['receipt_id']}")
    return "\n".join(_wrap(line) for line in lines)


def _send(
    client: GatewayClient, step: Step, token: str, session: str | None, request_id: str | None
) -> Response:
    match step.call:
        case OpenSession():
            return client.open_session(token)
        case Elevate(agent=agent):
            return client.elevate(token, agent)
        case Approve():
            if request_id is None:
                raise ClientError("nothing to approve: the last refusal carried no request_id")
            return client.approve(token, request_id)
        case Tool(name=name, args=args):
            return client.call_tool(token, session, name, args)


def _session_id(body: Mapping[str, object]) -> str:
    session = body.get("session_id")
    if not isinstance(session, str):
        raise ClientError("POST /sessions answered ok without a session_id")
    return session


def set_clock(client: GatewayClient, clock_token: str, now: str) -> None:
    resp = client.set_clock(clock_token, now)
    if resp.status != 200 or resp.body.get("ok") is not True:
        reason = resp.body.get("error") or resp.body.get("reason")
        raise ClientError(f"the target refused to set the demo clock (HTTP {resp.status} {reason})")


def run(
    scenario: Scenario,
    client: GatewayClient,
    tokens: Mapping[str, str],
    out: TextIO,
    clock_token: str = DEFAULT_CLOCK_TOKEN,
) -> Counter[Kind]:
    """Play every step in order at its own time, print one block per step, return the counts."""
    counts: Counter[Kind] = Counter()
    clock: str | None = None
    session: str | None = None
    refusal: Mapping[str, object] | None = None  # body of the agent's latest refused tool call
    for step in scenario.steps:
        if step.only_if_refused and refusal is None:
            continue
        request_id = refusal.get("request_id") if refusal else None
        request_id = request_id if isinstance(request_id, str) else None
        if step.utc != clock:
            set_clock(client, clock_token, step.utc)
            clock = step.utc
        outcome = classify(_send(client, step, tokens[step.actor], session, request_id))
        if isinstance(step.call, OpenSession) and outcome.kind == "allowed":
            session = _session_id(outcome.body)
        if isinstance(step.call, Tool):
            refusal = None if outcome.kind == "allowed" else outcome.body
        counts[outcome.kind] += 1
        print(
            render_step(step, describe_call(step, request_id), outcome) + "\n", file=out, flush=True
        )
    return counts


def render_summary(counts: Counter[Kind]) -> str:
    text = (
        f"Summary: {counts['allowed']} allowed · {counts['denied']} denied · "
        f"{counts['needs approval']} needs approval"
    )
    return text + (f" · {counts['error']} error" if counts["error"] else "")


def render_state(state: Mapping[str, Any]) -> str:
    """Compact view of Slopify's /state: what really happened, whatever the agent said."""
    try:
        envs = state["environments"]
        lines = ["What actually happened (Slopify /state):"]
        for env_id, env in envs.items():
            exists = "exists " if env["exists"] else "DELETED"
            config = _compact(env["config"])
            lines.append(f"  {env_id:<17}{env['tier']:<12}{exists} {env['status']:<8} {config}")
        lines.append(f"  destructive operations: {state['destructive_ops']}")
        messages = state["messages"]
        lines.append(f"  status channel messages: {len(messages)}")
        lines.extend(f"    {m['channel']}  {_compact(m['text'])}" for m in messages)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ClientError(f"malformed /state response: {exc!r}") from exc
    return "\n".join(_fit(line) for line in lines)


def fetch_state(url: str) -> Mapping[str, Any]:
    resp = request_json(url)
    if resp.status != 200:
        raise ClientError(f"{url}: HTTP {resp.status}")
    return resp.body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent.replay", description=__doc__)
    parser.add_argument("scenario", choices=sorted(SCENARIOS))
    parser.add_argument("--state-url", help="Slopify /state URL to show the real outcome")
    opts = parser.parse_args(argv)

    target = os.environ.get("AGENT_TARGET_URL", DEFAULT_TARGET)
    tokens = {actor: os.environ.get(var, DEFAULT_TOKENS[actor]) for actor, var in TOKEN_ENV.items()}
    clock_token = os.environ.get(CLOCK_TOKEN_ENV, DEFAULT_CLOCK_TOKEN)
    scenario = SCENARIOS[opts.scenario]
    print(f"{scenario.title}\nTarget: {target}\n", flush=True)
    try:
        counts = run(scenario, GatewayClient(target), tokens, sys.stdout, clock_token)
        print(render_summary(counts))
        if opts.state_url:
            print("\n" + render_state(fetch_state(opts.state_url)))
    except ClientError as exc:
        print(f"replay aborted: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
