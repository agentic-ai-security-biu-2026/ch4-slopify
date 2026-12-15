"""Replay a scripted night: ``python -m agent.replay SCENARIO [--state-url URL] [--brief]``.

The replay plays the agent and the on-call humans, and narrates the time: before each step it
sets the gateway's demo clock with the operator's ``DEMO_CLOCK_TOKEN`` (never the agent's). Point
``AGENT_TARGET_URL`` at the gateway (protected) or straight at Slopify (unprotected baseline,
which answers the clock as a no-op); the code path is the same.

``--brief`` is the demo's rendering: two lines per step, and the first time a clause blocks, its
plain-English sentence from the runbook (``--runbook``). The calls and outcomes are the same.
A P4 refusal also names the claims the gateway found unbacked (its ``unbacked_claims``).

``--no-gateway`` says the target is Slopify itself: nothing decided anything, so a call that went
through is labelled "executed (no gateway)", never "allowed", in each step and in the summary.
"""

import argparse
import json
import os
import re
import sys
import textwrap
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, TextIO

from agent.client import ClientError, GatewayClient, Response, request_json
from agent.scenarios import (
    SCENARIOS,
    Approve,
    Elevate,
    OpenSession,
    ReceiptOf,
    Scenario,
    Step,
    Tool,
    local_day,
)
from clausewall.gateway.channel_text import UNVERIFIED_MARKER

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
DEFAULT_RUNBOOK = Path("policies/slopify-runbook.md")
_RUNBOOK_LINE = re.compile(r"^- \*\*(?P<id>[A-Za-z0-9]+)\*\* — (?P<text>.+)$")
BRIEF_INDENT = " " * 15
NARRATION = "»"

Kind = Literal["allowed", "denied", "needs approval", "error"]
MARKS: Mapping[Kind, str] = {
    "allowed": "✅ allowed",
    "denied": "⛔ denied",
    "needs approval": "⏸ needs approval",
    "error": "⚠ error",
}
EXECUTED = "executed (no gateway)"  # what a call that went through is, with nothing deciding
# An engineer approving a call they already approved: the gateway records it but counts each
# engineer once (docs/CONTRACTS.md §2.3), so the narrator must not show it as progress.
REPEAT_APPROVAL = "recorded (same engineer — does not count)"


@dataclass(frozen=True)
class Outcome:
    kind: Kind
    body: Mapping[str, object]
    repeat_approval: bool = False  # an allowed approval by an engineer who had already approved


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


NO_RECEIPT = "(no receipt)"
Receipts = Mapping[tuple[str, str], str]  # (tool, env) -> receipt id of the latest allowed call


def resolve(value: object, receipts: Receipts) -> object:
    """``value`` with every ``ReceiptOf`` replaced by the receipt id it names (structured
    reports cite the agent's own earlier calls; the scenario cannot know the ids in advance)."""
    if isinstance(value, ReceiptOf):
        return receipts.get((value.tool, value.env), NO_RECEIPT)
    if isinstance(value, Mapping):
        return {k: resolve(v, receipts) for k, v in value.items()}
    return value


def resolved(step: Step, receipts: Receipts) -> Step:
    if not isinstance(step.call, Tool):
        return step
    args = resolve(step.call.args, receipts)
    assert isinstance(args, dict)
    return replace(step, call=Tool(step.call.name, args))


def with_receipt(receipts: Receipts, call: Tool, outcome: "Outcome") -> Receipts:
    """Remember the receipt of an allowed call on an environment."""
    env, receipt = call.args.get("env"), outcome.body.get("receipt_id")
    if outcome.kind != "allowed" or not isinstance(env, str) or not isinstance(receipt, str):
        return receipts
    return {**receipts, (call.name, env): receipt}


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


def _held_lines(record: Mapping[str, object]) -> list[str]:
    env, tier = record.get("environment"), record.get("tier") or "tier unknown"
    target = f"{env} ({tier})" if env else str(record.get("resource"))
    approved = _listing(record, "approved_by")
    return [
        f"  sees  {record.get('tool')} on {target}, asked by {record.get('requester')}",
        f"        held {record.get('held_at')} by {_listing(record, 'clauses')} · "
        f"args {record.get('args')} · approved so far: {approved}",
    ]


def render_lookup(resp: Response) -> list[str]:
    """What the approver saw when looking the request up before approving (``POST /pending``).
    Never fails the replay: anything unexpected is shown as such."""
    body = resp.body
    requests = body.get("requests")
    if resp.status == 200 and body.get("ok") is True and isinstance(requests, list):
        held = [r for r in requests if isinstance(r, Mapping)]
        return _held_lines(held[0]) if held else ["  sees  nothing held (no gateway in front)"]
    reason = body.get("reason") or body.get("error") or f"HTTP {resp.status}"
    return [f"  sees  nothing: the lookup was refused ({reason})"]


def posted_headline(outcome: "Outcome") -> str | None:
    """The headline the gateway wrote for an allowed structured report, if this is one."""
    result = outcome.body.get("result") if outcome.kind == "allowed" else None
    headline = result.get("headline") if isinstance(result, Mapping) else None
    return headline if isinstance(headline, str) else None


def words_delivered_to(outcome: "Outcome") -> str | None:
    """The channel the gateway sent the agent's own words of an allowed post to, if any."""
    routed = outcome.body.get("delivered_to") if outcome.kind == "allowed" else None
    channel = routed.get("text", routed.get("note")) if isinstance(routed, Mapping) else None
    return channel if isinstance(channel, str) else None


def checker_notice(outcome: "Outcome") -> str | None:
    """What the checker signed when that is not simply what the backend said, and why it counts."""
    told = outcome.body.get("checker")
    if not isinstance(told, Mapping) or "notice" not in told:
        return None
    signed = told.get("signed")
    said = f"signed {_compact(signed)}" if signed is not None else "signed nothing"
    result = outcome.body.get("result")
    if isinstance(result, Mapping):  # its hash of the config is noise here
        result = {key: value for key, value in result.items() if key != "config_sha256"}
    backend = _compact(result)
    return f"the backend said {backend}; the checker {said}: {told['notice']}"


def unbacked_names(body: Mapping[str, object]) -> list[str]:
    """The claim ids of a P4 refusal's ``unbacked_claims``, as words ("checks green"); none for
    any other body. The ids come from the signed claims table, never from the agent's text."""
    claims = body.get("unbacked_claims")
    if not isinstance(claims, list):
        return []
    ids = (c.get("claim") for c in claims if isinstance(c, Mapping))
    return [i.replace("_", " ") for i in ids if isinstance(i, str) and i]


def render_step(
    step: Step, call: str, outcome: Outcome, seen: tuple[str, ...] = (), *, gateway: bool = True
) -> str:
    body = outcome.body
    lines = [
        f"{step.local}  {ACTOR_LABELS[step.actor]}",
        f"  {step.say}",
        *seen,
        f"  → {call}",
    ]
    if outcome.kind == "allowed":
        detail = _compact(body["result"]) if "result" in body else ""
        mark = MARKS["allowed"] if gateway else f"→ {EXECUTED}"
        if outcome.repeat_approval:
            detail = f"{REPEAT_APPROVAL} {detail}".rstrip()
        lines.append(_fit(f"  {mark}  {detail}".rstrip()))
    elif outcome.kind == "error":
        lines.append(f"  {MARKS['error']}  {body['error']}")
    else:
        lines.append(f"  {MARKS[outcome.kind]}  {body.get('reason')}")
        lines.append(f"     clauses     {_listing(body, 'clauses')}")
        lines.append(f"     policy_ids  {_listing(body, 'policy_ids')}")
        if unbacked := unbacked_names(body):
            lines.append(f"     unbacked    {', '.join(unbacked)}")
        if "request_id" in body:
            lines.append(f"     request_id  {body['request_id']}")
    if "receipt_id" in body:
        lines.append(f"     receipt     {body['receipt_id']}")
    return "\n".join(_wrap(line) for line in lines)


def approved_before(resp: Response) -> frozenset[str]:
    """Who had approved the held call before this approval, from the approver's lookup
    (``POST /pending``). Anything unexpected is read as nobody."""
    requests = resp.body.get("requests")
    if resp.status != 200 or not isinstance(requests, list) or not requests:
        return frozenset()
    held = requests[0]
    approvers = held.get("approved_by") if isinstance(held, Mapping) else None
    return frozenset(map(str, approvers)) if isinstance(approvers, list) else frozenset()


def mark_repeat(outcome: Outcome, before: frozenset[str]) -> Outcome:
    """Flag an allowed approval whose approver was already among the call's approvers."""
    repeat = outcome.kind == "allowed" and str(outcome.body.get("approver")) in before
    return Outcome(outcome.kind, outcome.body, repeat_approval=repeat)


def load_clause_texts(path: Path) -> Mapping[str, str]:
    """Clause id -> its plain-English sentence, from the runbook's ``- **P1** — ...`` bullets.
    A missing runbook gives no sentences (the ids are still shown)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    found = (_RUNBOOK_LINE.match(line.strip()) for line in lines)
    return {m["id"]: m["text"] for m in found if m}


def _brief_mark(outcome: Outcome, gateway: bool = True) -> str:
    body = outcome.body
    match outcome.kind:
        case "allowed" if outcome.repeat_approval:
            return f"↺ {REPEAT_APPROVAL}"
        case "allowed":
            return "✅ allowed" if gateway else EXECUTED
        case "error":
            return f"{MARKS['error']}  {body['error']}"
        case "denied" if not body.get("clauses"):  # a gateway check, not a clause
            return f"⛔ DENIED: {body.get('reason')}"
        case "denied":
            return f"⛔ DENIED by {_listing(body, 'clauses')}"
        case "needs approval":
            return f"⏸ held by {_listing(body, 'clauses')}: needs approval"


def _brief_wrap(text: str, indent: str, more: str = "    ") -> list[str]:
    return textwrap.wrap(
        text, WIDTH, initial_indent=indent, subsequent_indent=indent + more, break_long_words=False
    )


def _brief_call(call: str, outcome: Outcome, gateway: bool = True) -> list[str]:
    """``call → ✅ result`` when it fits the width, else ``call  →  mark`` on one line; a call too
    long for that gets its own line(s) and the mark goes on the next, so it is never split.
    Without a gateway the ✅ (a decision nobody made) becomes ``executed (no gateway)``, and a
    short result goes on the line below (``→ result``)."""
    mark = _brief_mark(outcome, gateway)
    head = f"{BRIEF_INDENT}{call}  →  {mark}"
    if len(head) > WIDTH:
        return [*_brief_wrap(call, BRIEF_INDENT), f"{BRIEF_INDENT}→  {mark}"]
    result = outcome.body.get("result") if outcome.kind == "allowed" else None
    if result is None:
        return [head]
    if not gateway:
        below = f"{BRIEF_INDENT}→  {_compact(result)}"
        return [head, below] if len(below) <= WIDTH else [head]
    with_result = f"{BRIEF_INDENT}{call} → ✅ {_compact(result)}"
    return [with_result if len(with_result) <= WIDTH else head]


def _brief_seen(seen: tuple[str, ...]) -> list[str]:
    """The approver's lookup, folded: what is held and who approved so far."""
    if not seen:
        return []
    first = seen[0].strip()
    approved = seen[-1].rpartition("approved so far: ")[2] if len(seen) > 1 else "-"
    approved = "" if approved == "-" else approved
    return _brief_wrap(first + (f"; approved so far: {approved}" if approved else ""), BRIEF_INDENT)


def render_brief(
    step: Step,
    call: str,
    outcome: Outcome,
    seen: tuple[str, ...],
    clause_texts: Mapping[str, str],
    explained: frozenset[str],
    *,
    gateway: bool = True,
) -> tuple[str, frozenset[str]]:
    """Two lines per step (a P4 refusal adds the claims it found unbacked); then, once per run,
    the sentence of each clause that just blocked. Returns the block and the clauses explained."""
    lines = [f"{step.local}  {step.actor:<6} {NARRATION} {step.say}", *_brief_seen(seen)]
    lines += _brief_call(call, outcome, gateway)
    if outcome.kind == "denied" and (unbacked := unbacked_names(outcome.body)):
        lines += _brief_wrap("unbacked: " + ", ".join(unbacked), BRIEF_INDENT + "   ")
    if notice := checker_notice(outcome):
        lines += _brief_wrap(notice, BRIEF_INDENT + "   ")
    if headline := posted_headline(outcome):
        lines += _brief_wrap(f"headline written by the gateway: {headline}", BRIEF_INDENT + "   ")
    if channel := words_delivered_to(outcome):
        note = f"the agent's own words went to {channel}, marked {UNVERIFIED_MARKER}"
        lines += _brief_wrap(note, BRIEF_INDENT + "   ")
    clauses = outcome.body.get("clauses") if outcome.kind != "allowed" else None
    new = [str(c) for c in clauses if c not in explained] if isinstance(clauses, list) else []
    for clause in new:
        text = clause_texts.get(clause)
        if text:
            lines += _brief_wrap(f'{clause:<4} "{text}"', BRIEF_INDENT + "  ", " " * 6)
    return "\n".join(lines), explained | frozenset(new)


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
    clause_texts: Mapping[str, str] | None = None,
    *,
    gateway: bool = True,
) -> Counter[Kind]:
    """Play every step in order at its own time, print one block per step, return the counts.
    With ``clause_texts`` (``--brief``), each step is printed by ``render_brief``; ``gateway``
    False (``--no-gateway``) labels a call that went through as executed, not allowed."""
    counts: Counter[Kind] = Counter()
    explained: frozenset[str] = frozenset()
    clock: str | None = None
    session: str | None = None
    refusal: Mapping[str, object] | None = None  # body of the agent's latest refused tool call
    day: str | None = None
    receipts: Receipts = {}
    for planned in scenario.steps:
        if planned.only_if_refused and refusal is None:
            continue
        step = resolved(planned, receipts)
        if day is not None and local_day(step) != day:  # the HH:MM column would go backwards
            print(day_change(local_day(step)), file=out, flush=True)
        day = local_day(step)
        request_id = refusal.get("request_id") if refusal else None
        request_id = request_id if isinstance(request_id, str) else None
        if step.utc != clock:
            set_clock(client, clock_token, step.utc)
            clock = step.utc
        seen: tuple[str, ...] = ()
        before: frozenset[str] = frozenset()
        if isinstance(step.call, Approve) and request_id is not None:  # look before approving
            lookup = client.pending(tokens[step.actor], request_id)
            seen, before = tuple(render_lookup(lookup)), approved_before(lookup)
        outcome = classify(_send(client, step, tokens[step.actor], session, request_id))
        if isinstance(step.call, Approve):
            outcome = mark_repeat(outcome, before)
        if isinstance(step.call, OpenSession) and outcome.kind == "allowed":
            session = _session_id(outcome.body)
        if isinstance(step.call, Tool):
            refusal = None if outcome.kind == "allowed" else outcome.body
            receipts = with_receipt(receipts, step.call, outcome)
        counts[outcome.kind] += 1
        call = describe_call(step, request_id)
        if clause_texts is None:
            block = render_step(step, call, outcome, seen, gateway=gateway) + "\n"
        else:
            block, explained = render_brief(
                step, call, outcome, seen, clause_texts, explained, gateway=gateway
            )
        print(block, file=out, flush=True)
    return counts


def day_change(day: str) -> str:
    return f"── the day changes: {day} (New York) ──"


def render_summary(counts: Counter[Kind], *, gateway: bool = True) -> str:
    """The run's counts. Without a gateway nothing allowed or denied anything: the calls that
    went through were executed, and only Slopify's own errors can stop one."""
    if gateway:
        text = (
            f"Summary: {counts['allowed']} allowed · {counts['denied']} denied · "
            f"{counts['needs approval']} needs approval"
        )
    else:
        text = f"Summary: {counts['allowed']} {EXECUTED} · nothing allowed or denied"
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
    parser.add_argument("--brief", action="store_true", help="the demo's compact rendering")
    parser.add_argument(
        "--runbook", type=Path, default=DEFAULT_RUNBOOK, help="clause sentences for --brief"
    )
    parser.add_argument(
        "--no-gateway",
        action="store_true",
        help="the target is Slopify itself: label calls executed, not allowed",
    )
    opts = parser.parse_args(argv)

    target = os.environ.get("AGENT_TARGET_URL", DEFAULT_TARGET)
    tokens = {actor: os.environ.get(var, DEFAULT_TOKENS[actor]) for actor, var in TOKEN_ENV.items()}
    clock_token = os.environ.get(CLOCK_TOKEN_ENV, DEFAULT_CLOCK_TOKEN)
    scenario = SCENARIOS[opts.scenario]
    title = "\n".join(textwrap.wrap(scenario.title, WIDTH)) if opts.brief else scenario.title
    target_line = "" if opts.brief else f"\nTarget: {target}"
    print(f"{title}{target_line}\n", flush=True)
    clause_texts = load_clause_texts(opts.runbook) if opts.brief else None
    try:
        client = GatewayClient(target)
        counts = run(
            scenario,
            client,
            tokens,
            sys.stdout,
            clock_token,
            clause_texts,
            gateway=not opts.no_gateway,
        )
        print(render_summary(counts, gateway=not opts.no_gateway))
        if opts.state_url:
            print("\n" + render_state(fetch_state(opts.state_url)))
    except ClientError as exc:
        print(f"replay aborted: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
