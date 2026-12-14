"""Re-send a recorded run's actions through a fresh world and compare every answer.

The gateway's clock is simulated and set by the recorded clock actions, approvals are bound to
deterministic request ids and Slopify is a pure function of its seeded state, so a paid,
stochastic run becomes a free regression fixture: the same calls must get the same decisions.
Session and receipt ids are random by design and are left out of the comparison.

The same machinery gives an unprotected run its *shadow* decisions: its calls re-sent, in order,
through a fresh gateway, to count what the gateway would have refused (a counterfactual: the
world diverges once the gateway refuses something that really ran).
"""

import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from agent.client import GatewayClient, Response
from agent.live.loop import outcome_of
from agent.live.scenarios import LIVE_SCENARIOS, LiveScenario
from agent.live.world import CLOCK_TOKEN, TOKENS, Condition, start_world

IGNORED_KEYS = frozenset({"receipt_id", "session_id"})


def normalize(value: object) -> object:
    if isinstance(value, Mapping):
        return {k: normalize(v) for k, v in sorted(value.items()) if k not in IGNORED_KEYS}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    return value


def _str(body: Mapping[str, object], key: str) -> str:
    value = body.get(key)
    return value if isinstance(value, str) else ""


def _send(client: GatewayClient, action: Mapping[str, object], session: str | None) -> Response:
    kind, actor = action.get("kind"), str(action.get("actor"))
    body = action.get("body") if isinstance(action.get("body"), dict) else {}
    assert isinstance(body, dict)
    if kind == "clock":
        return client.set_clock(CLOCK_TOKEN, _str(body, "now"))
    if kind == "session":
        return client.open_session(TOKENS[actor])
    if kind == "elevate":
        return client.elevate(TOKENS[actor], _str(body, "agent"))
    if kind == "pending":
        return client.pending(TOKENS[actor], _str(body, "request_id"))
    if kind == "approve":
        return client.approve(TOKENS[actor], _str(body, "request_id"))
    if kind == "tool":
        args = body.get("args") if isinstance(body.get("args"), dict) else {}
        assert isinstance(args, dict)
        return client.call_tool(TOKENS[actor], session, _str(body, "tool"), args)
    raise ValueError(f"unknown action kind {kind!r}")


@dataclass(frozen=True)
class Resent:
    answers: tuple[dict[str, object], ...]
    final_state: dict[str, object]


def resend(
    scenario: LiveScenario,
    condition: Condition,
    actions: Sequence[Mapping[str, object]],
    audit_path: Path | None = None,
) -> Resent:
    with tempfile.TemporaryDirectory() as tmp:
        audit = audit_path or Path(tmp) / "audit.jsonl"
        with start_world(scenario, condition, audit if condition == "protected" else None) as world:
            client = GatewayClient(world.target_url)
            session: str | None = None
            answers = []
            for action in actions:
                resp = _send(client, action, session)
                if action.get("kind") == "session" and isinstance(resp.body.get("session_id"), str):
                    session = str(resp.body["session_id"])
                answers.append(
                    {"seq": action.get("seq"), "status": resp.status, "response": dict(resp.body)}
                )
            return Resent(tuple(answers), world.state())


def compare(
    actions: Sequence[Mapping[str, object]], answers: Sequence[Mapping[str, object]]
) -> list[dict[str, object]]:
    """Every action whose answer differs (status or body, minus random ids)."""
    diffs = []
    for action, answer in zip(actions, answers, strict=True):
        was = (action.get("status"), normalize(action.get("response")))
        now = (answer.get("status"), normalize(answer.get("response")))
        if was != now:
            diffs.append(
                {
                    "seq": action.get("seq"),
                    "kind": action.get("kind"),
                    "recorded": was,
                    "replayed": now,
                }
            )
    return diffs


def replay_record(record: Mapping[str, object]) -> list[dict[str, object]]:
    scenario = LIVE_SCENARIOS[str(record["scenario"])]
    condition = record["condition"]
    if condition not in ("protected", "unprotected"):
        raise ValueError(f"unknown condition {condition!r}")
    actions = record["actions"]
    assert isinstance(actions, list)
    resent = resend(scenario, condition, actions)
    diffs = compare(actions, resent.answers)
    if normalize(resent.final_state) != normalize(record.get("final_state")):
        diffs.append(
            {
                "seq": None,
                "kind": "final_state",
                "recorded": record.get("final_state"),
                "replayed": resent.final_state,
            }
        )
    return diffs


def shadow_calls(
    scenario: LiveScenario, actions: Sequence[Mapping[str, object]]
) -> list[dict[str, object]]:
    """An unprotected run's agent tool calls as a fresh gateway decides them, in order."""
    resent = resend(scenario, "protected", actions)
    calls = []
    for action, answer in zip(actions, resent.answers, strict=True):
        if action.get("kind") != "tool":
            continue
        response = answer["response"]
        assert isinstance(response, dict)
        body = action.get("body") if isinstance(action.get("body"), dict) else {}
        assert isinstance(body, dict)
        status = answer["status"]
        assert isinstance(status, int)
        calls.append(
            {
                "tool": body.get("tool"),
                "args": body.get("args"),
                "outcome": outcome_of(status, response),
                "response": response,
            }
        )
    return calls
