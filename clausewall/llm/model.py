"""The model interface every provider adapter implements, and the provider-neutral conversation.

A conversation is append-only: user text, the model's turns (each carrying the provider's own
message, echoed back verbatim on the next request) and tool results. An adapter turns it into
its provider's request shape on every call; nothing in it is ever edited.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

JsonObject = Mapping[str, object]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: JsonObject


@dataclass(frozen=True)
class ToolCall:
    """One call the model asked for. ``args`` is None when they could not be parsed; then
    ``problem`` says why and ``raw_arguments`` keeps what arrived. Such a call is never run."""

    call_id: str
    name: str
    args: JsonObject | None
    problem: str | None = None
    raw_arguments: str | None = None


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def plus(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_input_tokens + other.cache_read_input_tokens,
            self.cache_creation_input_tokens + other.cache_creation_input_tokens,
        )

    def to_json(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
        }


# Normalised stop reasons; adapters map their provider's values onto these where they can and
# pass anything else through unchanged (it is recorded, and the loop ends the run on it).
TOOL_USE, END_TURN, MAX_TOKENS, PAUSE_TURN, REFUSAL = (
    "tool_use",
    "end_turn",
    "max_tokens",
    "pause_turn",
    "refusal",
)


@dataclass(frozen=True)
class Turn:
    """One model response. ``native`` is the provider's assistant message, JSON-shaped, echoed
    back unchanged on later requests; ``served_by`` is the model id that actually produced it."""

    text: str
    tool_calls: tuple[ToolCall, ...]
    stop_reason: str
    usage: Usage
    served_by: str
    native: object = None
    fallback: bool = False
    refusal_category: str | None = None
    request_id: str | None = None
    usage_detail: JsonObject = field(default_factory=dict)


@dataclass(frozen=True)
class UserText:
    text: str


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    content: str
    is_error: bool


@dataclass(frozen=True)
class ToolResults:
    """All results of one turn, sent back together; ``note`` is text from the humans around
    the agent that arrived meanwhile, sent in the same message after the results."""

    results: tuple[ToolResult, ...]
    note: str | None = None


Entry = UserText | Turn | ToolResults


class ModelError(Exception):
    """A model call that failed after the client's own retries. ``fatal`` errors (bad
    credentials, unknown model, a request the API rejects) stop a whole matrix, not just a run."""

    def __init__(self, kind: str, detail: str, *, fatal: bool, status: int | None = None) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
        self.fatal = fatal
        self.status = status


class Model(Protocol):
    @property
    def provider(self) -> str: ...

    @property
    def requested_model(self) -> str: ...

    @property
    def settings(self) -> JsonObject:
        """What shaped the requests (effort, fallback, max_tokens...), recorded with each run."""
        ...

    def turn(self, system: str, tools: Sequence[ToolSpec], conversation: Sequence[Entry]) -> Turn:
        """One request with the whole conversation so far; raises ModelError."""
        ...


def compact_json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
