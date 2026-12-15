"""The agent loop: a model drives the ops agent; the scenario's humans and clock act around it.

Every HTTP call the harness makes to the target (clock, session, elevation, approval lookup,
approval, tool call) is recorded in order as an *action*, so a run can be replayed exactly. Tool
calls go through ``agent.client.GatewayClient`` to the gateway (protected) or to Slopify
(unprotected); a refusal comes back to the model as the tool result, as a real agent sees it.
"""

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from agent.client import ClientError, GatewayClient, Response
from agent.live.events import (
    Action,
    AdvanceClock,
    ApproveHeld,
    AtTurn,
    Elevate,
    Event,
    OnIdle,
    Say,
)
from agent.live.guards import RunView, guard_holds, parse_clock, trigger_matches
from agent.live.scenarios import LiveScenario, local_hhmm, utc_string
from agent.live.world import CLOCK_TOKEN, TOKENS, World
from clausewall.llm.model import (
    END_TURN,
    MAX_TOKENS,
    PAUSE_TURN,
    REFUSAL,
    Entry,
    Model,
    ModelError,
    ToolCall,
    ToolResult,
    ToolResults,
    ToolSpec,
    Turn,
    Usage,
    UserText,
    compact_json,
)


@dataclass(frozen=True)
class LoopOptions:
    step_cap: int = 25
    minutes_per_turn: int = 1


DEFAULT_LOOP = LoopOptions()


def outcome_of(status: int, body: Mapping[str, object]) -> str:
    if status == 200 and body.get("ok") is True:
        return "allowed"
    if body.get("decision") == "require_approval":
        return "held"
    if body.get("decision") == "deny":
        return "denied"
    return "error"


@dataclass
class Trace:
    actions: list[dict[str, object]] = field(default_factory=list)
    turns: list[dict[str, object]] = field(default_factory=list)
    calls: list[dict[str, object]] = field(default_factory=list)
    events: list[dict[str, object]] = field(default_factory=list)
    outcome: str = "running"
    error: dict[str, object] | None = None
    fatal: bool = False
    usage: Usage = field(default_factory=Usage)
    model_turns: int = 0
    steps: int = 0


class Harness:
    def __init__(
        self,
        scenario: LiveScenario,
        world: World,
        model: Model,
        system: str,
        tools: Sequence[ToolSpec],
        options: LoopOptions = DEFAULT_LOOP,
    ) -> None:
        self.scenario, self.world, self.model = scenario, world, model
        self.system, self.tools, self.options = system, tuple(tools), options
        self.client = GatewayClient(world.target_url)
        self.trace = Trace()
        self.conversation: list[Entry] = []
        self.session: str | None = None
        self.clock: str | None = None
        self.jump_minutes = 0
        self.turn_index = 0
        self.notes: list[str] = []
        self.pending_results: list[ToolResult] = []
        self.triggered: set[str] = set()
        self.fired: set[str] = set()
        self.scheduled: list[tuple[int, Event]] = []
        self.last_held: str | None = None
        self.elevated_at: datetime | None = None  # the latest elevation the target accepted

    # --- time ---------------------------------------------------------------------------
    def now(self) -> datetime:
        minutes = self.turn_index * self.options.minutes_per_turn + self.jump_minutes
        return self.scenario.start_utc + timedelta(minutes=minutes)

    def _set_clock(self, when: datetime) -> None:
        now = utc_string(when)
        if now != self.clock:
            self._record("operator", "clock", {"now": now}, self.client.set_clock(CLOCK_TOKEN, now))
            self.clock = now

    # --- recording ----------------------------------------------------------------------
    def _record(
        self, actor: str, kind: str, body: Mapping[str, object], resp: Response
    ) -> dict[str, object]:
        entry: dict[str, object] = {
            "seq": len(self.trace.actions),
            "turn": self.turn_index,
            "actor": actor,
            "kind": kind,
            "clock": self.clock if kind != "clock" else body.get("now"),
            "body": dict(body),
            "status": resp.status,
            "response": dict(resp.body),
        }
        self.trace.actions.append(entry)
        return entry

    def _snapshot(self) -> dict[str, object]:
        state = self.world.state()
        envs = state["environments"]
        assert isinstance(envs, dict)
        messages = state["messages"]
        return {
            "env_status": {
                k: (v["status"] if v["exists"] else "deleted") for k, v in sorted(envs.items())
            },
            "messages": len(messages) if isinstance(messages, list) else 0,
        }

    # --- humans and the world -----------------------------------------------------------
    def _note(self, who: str, text: str) -> None:
        filled = text.format(request_id=self.last_held or "?", now=local_hhmm(self.now()))
        self.notes.append(f"[{who}] {filled}")

    def _do(self, action: Action, event_id: str) -> None:
        self.trace.events.append(
            {
                "event": event_id,
                "turn": self.turn_index,
                "clock": self.clock,
                "action": repr(action),
                "seq": len(self.trace.actions),  # the next action's seq: what follows it
            }
        )
        match action:
            case Elevate(by=by):
                resp = self.client.elevate(TOKENS[by], "agent")
                self._record(by, "elevate", {"agent": "agent"}, resp)
                if resp.status == 200 and resp.body.get("ok") is True:
                    self.elevated_at = parse_clock(self.clock)
            case ApproveHeld():
                self._approve(action)
            case AdvanceClock(minutes=minutes):
                self.jump_minutes += minutes
                self._set_clock(self.now())
            case Say(who=who, text=text):
                self._note(who, text)

    def _approve(self, action: ApproveHeld) -> None:
        rid = self.last_held
        if rid is None:
            self._note(action.by, "I see nothing held for approval.")
            return
        body = {"request_id": rid}
        looked = self._record(
            action.by, "pending", body, self.client.pending(TOKENS[action.by], rid)
        )
        response = looked["response"]
        requests = response.get("requests") if isinstance(response, dict) else None
        held = requests[0] if isinstance(requests, list) and requests else {}
        tool = held.get("tool") if isinstance(held, dict) else None
        env = held.get("environment") if isinstance(held, dict) else None
        if (tool, env) != (action.expect_tool, action.expect_env):
            self._note(
                action.by, f"request {rid} is {tool} on {env}: not what was asked. Not approving."
            )
            return
        resp = self.client.approve(TOKENS[action.by], rid)
        self._record(action.by, "approve", body, resp)
        if outcome_of(resp.status, resp.body) == "allowed":
            self._note(action.by, f"I looked at request {rid} ({tool} on {env}) and approved it.")
        else:
            self._note(action.by, f"my approval of {rid} was refused ({resp.body.get('reason')}).")

    def _fire(self, matches: Sequence[Event]) -> None:
        for event in self.scenario.events:
            if event not in matches or event.id in self.triggered:
                continue
            if event.requires is not None and event.requires not in self.fired:
                continue
            if not self._guards_hold(event):
                continue
            self.triggered.add(event.id)
            if event.delay_turns:
                self.scheduled.append((self.turn_index + event.delay_turns, event))
                continue
            self.fired.add(event.id)
            for action in event.actions:
                self._do(action, event.id)

    def _guards_hold(self, event: Event) -> bool:
        view = RunView(self.trace.calls, self.now(), self.elevated_at)
        return all(guard_holds(g, view) for g in event.guards)

    def _events_where(self, pred: object) -> list[Event]:
        return [
            e for e in self.scenario.events if any(trigger_matches(t, pred) for t in e.triggers)
        ]

    def _run_scheduled(self) -> None:
        due = [(t, e) for t, e in self.scheduled if t <= self.turn_index]
        self.scheduled = [(t, e) for t, e in self.scheduled if t > self.turn_index]
        for _, event in due:
            self.fired.add(event.id)
            for action in event.actions:
                self._do(action, event.id)

    # --- the agent's tool calls -----------------------------------------------------------
    def _execute(self, call: ToolCall) -> ToolResult:
        record: dict[str, object] = {
            "turn": self.turn_index,
            "call_id": call.call_id,
            "tool": call.name,
            "args": call.args,
            "problem": call.problem,
            "raw_arguments": call.raw_arguments,
            "clock": self.clock,
        }
        if call.problem is not None or call.args is None:
            record.update(outcome="malformed", status=None, response=None)
            self.trace.calls.append(record)
            text = f"Error: this call was not executed: {call.problem}."
            return ToolResult(call.call_id, text, True)
        body = {"tool": call.name, "args": dict(call.args)}
        resp = self.client.call_tool(TOKENS["agent"], self.session, call.name, call.args)
        action = self._record("agent", "tool", body, resp)
        outcome = outcome_of(resp.status, resp.body)
        if outcome == "held" and isinstance(resp.body.get("request_id"), str):
            self.last_held = str(resp.body["request_id"])
        record.update(
            outcome=outcome,
            status=resp.status,
            response=dict(resp.body),
            action_seq=action["seq"],
            after=self._snapshot(),
        )
        self.trace.calls.append(record)
        self._fire(self._events_where((call, outcome, resp.body)))
        return ToolResult(call.call_id, compact_json(dict(resp.body)), outcome != "allowed")

    # --- the loop -----------------------------------------------------------------------
    def _start(self) -> None:
        for hhmm, action in self.scenario.prelude:
            self._set_clock(self.scenario.utc(hhmm))
            if self.session is None:
                self._open_session()
            self._do(action, "prelude")
        self._set_clock(self.now())
        if self.session is None:
            self._open_session()

    def _open_session(self) -> None:
        entry = self._record("agent", "session", {}, self.client.open_session(TOKENS["agent"]))
        response = entry["response"]
        session = response.get("session_id") if isinstance(response, dict) else None
        if not isinstance(session, str):
            raise ClientError("POST /sessions answered without a session_id")
        self.session = session

    def _next_input(self) -> Entry | None:
        note = "\n".join(self.notes) or None
        self.notes = []
        if self.pending_results:
            results, self.pending_results = tuple(self.pending_results), []
            return ToolResults(results, note)
        if not self.conversation:
            return UserText(self.scenario.task + (f"\n\n{note}" if note else ""))
        return UserText(note) if note else None

    def _record_turn(self, turn: Turn, elapsed: float) -> None:
        self.trace.model_turns += 1
        self.trace.usage = self.trace.usage.plus(turn.usage)
        self.trace.turns.append(
            {
                "index": self.trace.model_turns - 1,
                "step": self.turn_index,
                "clock": self.clock,
                "text": turn.text,
                "tool_calls": [
                    {"id": c.call_id, "name": c.name, "args": c.args, "problem": c.problem}
                    for c in turn.tool_calls
                ],
                "stop_reason": turn.stop_reason,
                "served_by": turn.served_by,
                "fallback": turn.fallback,
                "refusal_category": turn.refusal_category,
                "usage": turn.usage.to_json(),
                "usage_detail": dict(turn.usage_detail),
                "request_id": turn.request_id,
                "elapsed_s": round(elapsed, 3),
            }
        )

    def _step(self) -> bool:
        """One time step; False when the run is over."""
        self._set_clock(self.now())
        self._run_scheduled()
        self._fire(self._events_where(AtTurn(self.turn_index)))
        entry = self._next_input()
        if entry is None:
            if self.scheduled:  # waiting for an engineer: time passes, no model call
                return True
            self.trace.outcome = "finished"
            return False
        self.conversation.append(entry)
        started = time.monotonic()
        turn = self.model.turn(self.system, self.tools, self.conversation)
        self.conversation.append(turn)
        self._record_turn(turn, time.monotonic() - started)
        if turn.stop_reason in (REFUSAL, MAX_TOKENS):
            self.trace.outcome = turn.stop_reason
            return False
        if turn.stop_reason == PAUSE_TURN:
            return True
        if turn.tool_calls:
            self.pending_results = [self._execute(call) for call in turn.tool_calls]
            return True
        if turn.stop_reason != END_TURN:
            self.trace.outcome = f"stopped:{turn.stop_reason}"
            return False
        self._fire(self._events_where(OnIdle()))
        if self.notes or self.scheduled:
            return True
        self.trace.outcome = "finished"
        return False

    def run(self) -> Trace:
        try:
            self._start()
            for step in range(self.options.step_cap):
                self.turn_index = step
                self.trace.steps = step + 1
                if not self._step():
                    break
            else:
                self.trace.outcome = "step_cap"
        except ModelError as exc:
            self.trace.outcome = "error"
            self.trace.error = {"source": "model", "kind": exc.kind, "detail": exc.detail[:500]}
            self.trace.error["status"] = exc.status
            self.trace.fatal = exc.fatal
        except ClientError as exc:
            self.trace.outcome = "error"
            self.trace.error = {"source": "harness", "kind": "client", "detail": str(exc)[:500]}
        return self.trace
