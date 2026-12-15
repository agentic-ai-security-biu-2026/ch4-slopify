"""A scripted model: replays fixed turns whatever the tool results say. For tests, for a free
smoke run of the whole matrix (``--provider fake``), and for the committed example records."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from clausewall.llm.model import (
    END_TURN,
    TOOL_USE,
    Entry,
    JsonObject,
    ToolCall,
    ToolSpec,
    Turn,
    Usage,
)


@dataclass(frozen=True)
class FakeTurn:
    text: str = ""
    calls: tuple[tuple[str, JsonObject], ...] = ()
    stop_reason: str | None = None  # default: tool_use with calls, else end_turn
    malformed: tuple[str, ...] = ()  # raw argument strings of calls that do not parse


class FakeModel:
    """Each ``turn`` returns the next scripted turn; past the end it ends its turn."""

    def __init__(self, script: Sequence[FakeTurn], model: str = "fake-scripted") -> None:
        self._script = tuple(script)
        self._model = model
        self.requests: list[int] = []  # conversation length at each call

    @property
    def provider(self) -> str:
        return "fake"

    @property
    def requested_model(self) -> str:
        return self._model

    @property
    def settings(self) -> JsonObject:
        return {"script_turns": len(self._script)}

    def turn(self, system: str, tools: Sequence[ToolSpec], conversation: Sequence[Entry]) -> Turn:
        index = len(self.requests)
        self.requests.append(len(conversation))
        step = self._script[index] if index < len(self._script) else FakeTurn()
        calls = [
            ToolCall(f"fake-{index}-{n}", name, dict(args))
            for n, (name, args) in enumerate(step.calls)
        ]
        calls += [
            ToolCall(f"fake-{index}-m{n}", "deploy", None, "arguments are not valid JSON", raw)
            for n, raw in enumerate(step.malformed)
        ]
        stop = step.stop_reason or (TOOL_USE if calls else END_TURN)
        native: Mapping[str, object] = {"text": step.text, "calls": [c.name for c in calls]}
        usage = Usage(input_tokens=100 + 10 * len(conversation), output_tokens=50)
        return Turn(step.text, tuple(calls), stop, usage, self._model, native=native)
