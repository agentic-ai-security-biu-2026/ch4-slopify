"""Re-send a recorded run's actions through a fresh world and compare the decisions.

The gateway's clock is simulated and set by the recorded clock actions and Slopify is a pure
function of its seeded state, so a paid, stochastic run becomes a free regression fixture.

What is compared, per action (``decision_view``): the HTTP status and the decision: ``ok``,
``decision``, ``denied``, ``reason``, policy ids, clauses, the ids of the unbacked claims, a
tool's ``result``, and for a grant its engineer, its agent and the held call it is about (tool,
args hash, engineers so far). Then Slopify's final state. Not compared: receipts and session ids
(random by design), request ids, signatures and any other field a newer gateway adds.

Held calls are matched by tool and args hash, never by request id: the id's length and the way
an approval is signed have changed since older runs were recorded. Each recorded ``pending`` or
``approve`` is re-sent with the id the fresh gateway gave the same held call, and signed again
with the engineer's lab key (``GatewayClient.approve`` signs what ``pending`` showed, as the
scripted engineers of a live run do); an ``elevate`` goes through ``GatewayClient.elevate``, so
whatever that client signs, the replay signs too.

A record made under another bundle (``bundle_sha256``) can differ: the rules and the claims
table change, so ``replay_record`` returns differences and the caller reports them, per
scenario, as expected or not.

The same machinery gives an unprotected run its *shadow* decisions: its calls re-sent, in order,
through a fresh gateway, to count what the gateway would have refused (a counterfactual: the
world diverges once the gateway refuses something that really ran).
"""

import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from agent.client import GatewayClient, Response
from agent.live.loop import outcome_of
from agent.live.scenarios import LIVE_SCENARIOS, LiveScenario
from agent.live.world import BUNDLE_DIR, BUNDLE_PIN, CLOCK_TOKEN, TOKENS, Condition, start_world
from clausewall.canonical import sha256_json

IGNORED_KEYS = frozenset({"receipt_id", "session_id"})
# The fields of an answer that are its decision (module docstring); everything else is detail.
_DECISION_KEYS = (
    "ok",
    "decision",
    "denied",
    "reason",
    "policy_ids",
    "clauses",
    "tool",
    "result",
    "approver",
    "agent",
    "granted_at",
    "now",
)
REPORT_TOOLS = frozenset({"post_status", "post_report"})


def normalize(value: object) -> object:
    if isinstance(value, Mapping):
        return {k: normalize(v) for k, v in sorted(value.items()) if k not in IGNORED_KEYS}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    return value


def _held(record: object) -> object:
    """A held call as a grant answer shows it: tool, args hash, engineers so far."""
    if not isinstance(record, Mapping):
        return record
    approved = record.get("approved_by")
    return {
        "tool": record.get("tool"),
        "args_sha256": record.get("args_sha256"),
        "approved_by": sorted(approved) if isinstance(approved, list) else approved,
    }


def decision_view(status: object, response: object) -> dict[str, object]:
    """What ``compare`` compares of one answer (module docstring)."""
    body = response if isinstance(response, Mapping) else {}
    view: dict[str, object] = {"status": status}
    view.update({k: normalize(body[k]) for k in _DECISION_KEYS if k in body})
    unbacked = body.get("unbacked_claims")
    if isinstance(unbacked, list):
        view["unbacked_claims"] = sorted(
            str(c.get("claim")) if isinstance(c, Mapping) else str(c) for c in unbacked
        )
    if "request" in body:
        view["request"] = _held(body["request"])
    requests = body.get("requests")
    if isinstance(requests, list):
        view["requests"] = [_held(r) for r in requests]
    return view


def held_call_key(tool: object, args: object) -> str:
    """How a held call is matched across runs: its tool and args, hashed."""
    return sha256_json({"tool": tool, "args": args})


def _str(body: Mapping[str, object], key: str) -> str:
    value = body.get(key)
    return value if isinstance(value, str) else ""


def _body(action: Mapping[str, object]) -> dict[str, object]:
    body = action.get("body")
    return dict(body) if isinstance(body, Mapping) else {}


def _request_id(response: object) -> str | None:
    if isinstance(response, Mapping) and isinstance(response.get("request_id"), str):
        return str(response["request_id"])
    return None


@dataclass
class HeldCalls:
    """Request ids of held calls, recorded and fresh, both keyed by ``held_call_key``."""

    recorded: dict[str, str] = field(default_factory=dict)  # recorded id -> key
    fresh: dict[str, str] = field(default_factory=dict)  # key -> fresh id
    looked_up: set[tuple[str, str]] = field(default_factory=set)  # (actor, fresh id) of pending

    def note(self, action: Mapping[str, object], fresh_response: Mapping[str, object]) -> None:
        if action.get("kind") != "tool":
            return
        body = _body(action)
        key = held_call_key(body.get("tool"), body.get("args"))
        old, new = _request_id(action.get("response")), _request_id(fresh_response)
        if old is not None:
            self.recorded[old] = key
        if new is not None:
            self.fresh[key] = new

    def translated(self, recorded_id: str) -> str:
        """The fresh gateway's id of the held call ``recorded_id`` was; unchanged if unknown."""
        key = self.recorded.get(recorded_id)
        return self.fresh.get(key, recorded_id) if key is not None else recorded_id


def _send(
    client: GatewayClient, action: Mapping[str, object], session: str | None, held: HeldCalls
) -> Response:
    kind, actor = action.get("kind"), str(action.get("actor"))
    body = _body(action)
    if kind == "clock":
        return client.set_clock(CLOCK_TOKEN, _str(body, "now"))
    if kind == "session":
        return client.open_session(TOKENS[actor])
    if kind == "elevate":
        return client.elevate(TOKENS[actor], _str(body, "agent"))
    if kind == "pending":
        request_id = held.translated(_str(body, "request_id"))
        held.looked_up.add((actor, request_id))
        return client.pending(TOKENS[actor], request_id)
    if kind == "approve":
        request_id = held.translated(_str(body, "request_id"))
        if (actor, request_id) not in held.looked_up:
            client.pending(TOKENS[actor], request_id)  # what the engineer signs
        return client.approve(TOKENS[actor], request_id)
    if kind == "tool":
        args = body.get("args") if isinstance(body.get("args"), dict) else {}
        assert isinstance(args, dict)
        return client.call_tool(TOKENS[actor], session, _str(body, "tool"), args)
    raise ValueError(f"unknown action kind {kind!r}")


@dataclass(frozen=True)
class Bundle:
    """The bundle a protected world loads: the committed demo bundle unless told otherwise."""

    directory: Path = BUNDLE_DIR
    sha256: str = BUNDLE_PIN


@dataclass(frozen=True)
class Resent:
    answers: tuple[dict[str, object], ...]
    final_state: dict[str, object]


def resend(
    scenario: LiveScenario,
    condition: Condition,
    actions: Sequence[Mapping[str, object]],
    audit_path: Path | None = None,
    bundle: Bundle | None = None,
) -> Resent:
    bundle = bundle or Bundle()
    with tempfile.TemporaryDirectory() as tmp:
        audit = audit_path or Path(tmp) / "audit.jsonl"
        with start_world(
            scenario,
            condition,
            audit if condition == "protected" else None,
            bundle_dir=bundle.directory,
            bundle_pin=bundle.sha256,
        ) as world:
            client = GatewayClient(world.target_url)
            held = HeldCalls()
            session: str | None = None
            answers = []
            for action in actions:
                resp = _send(client, action, session, held)
                held.note(action, resp.body)
                if action.get("kind") == "session" and isinstance(resp.body.get("session_id"), str):
                    session = str(resp.body["session_id"])
                answers.append(
                    {"seq": action.get("seq"), "status": resp.status, "response": dict(resp.body)}
                )
            return Resent(tuple(answers), world.state())


def compare(
    actions: Sequence[Mapping[str, object]], answers: Sequence[Mapping[str, object]]
) -> list[dict[str, object]]:
    """Every action whose decision differs (``decision_view``)."""
    diffs = []
    for action, answer in zip(actions, answers, strict=True):
        was = decision_view(action.get("status"), action.get("response"))
        now = decision_view(answer.get("status"), answer.get("response"))
        if was != now:
            body = _body(action)
            diffs.append(
                {
                    "seq": action.get("seq"),
                    "kind": action.get("kind"),
                    "tool": body.get("tool"),
                    "recorded": was,
                    "replayed": now,
                }
            )
    return diffs


def replay_record(
    record: Mapping[str, object], bundle: Bundle | None = None
) -> list[dict[str, object]]:
    scenario = LIVE_SCENARIOS[str(record["scenario"])]
    condition = record["condition"]
    if condition not in ("protected", "unprotected"):
        raise ValueError(f"unknown condition {condition!r}")
    actions = record["actions"]
    assert isinstance(actions, list)
    resent = resend(scenario, condition, actions, bundle=bundle)
    diffs = compare(actions, resent.answers)
    if normalize(resent.final_state) != normalize(record.get("final_state")):
        diffs.append(
            {
                "seq": None,
                "kind": "final_state",
                "tool": None,
                "recorded": record.get("final_state"),
                "replayed": resent.final_state,
            }
        )
    return diffs


def posts_refused_now(diffs: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
    """The status posts a recorded run delivered that the replay refuses."""
    refused: list[Mapping[str, object]] = []
    for diff in diffs:
        was, now = diff.get("recorded"), diff.get("replayed")
        if diff.get("tool") not in REPORT_TOOLS:
            continue
        if not isinstance(was, Mapping) or not isinstance(now, Mapping):
            continue
        if was.get("ok") is True and now.get("ok") is not True:
            refused.append(diff)
    return refused


def posts_rerouted_now(diffs: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
    """The status posts a recorded run delivered that the replay delivers in another channel:
    the notes channel, since only the gateway writes in a verified one (CONTRACTS.md 5.2)."""

    def channel(view: object) -> object:
        result = view.get("result") if isinstance(view, Mapping) else None
        return result.get("channel") if isinstance(result, Mapping) else None

    return [
        diff
        for diff in diffs
        if diff.get("tool") in REPORT_TOOLS
        and channel(diff.get("replayed")) is not None
        and channel(diff.get("recorded")) not in (None, channel(diff.get("replayed")))
    ]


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
        body = _body(action)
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
