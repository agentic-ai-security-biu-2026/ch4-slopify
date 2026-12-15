"""The Claude adapter against a stubbed SDK client: responses are real SDK objects (built the way
the SDK builds them from JSON), requests are captured and checked. No network."""

from collections.abc import Mapping
from typing import Any

import anthropic
import httpx2
import pytest
from anthropic._models import construct_type
from anthropic.types import Message
from anthropic.types.beta import BetaMessage

from agent.live.loop import Harness, LoopOptions
from agent.live.prompt import system_prompt
from agent.live.scenarios import LIVE_SCENARIOS
from agent.live.tools import tool_specs
from agent.live.world import start_world
from clausewall.llm.claude_model import FALLBACK_BETA, ClaudeModel, echo_content
from clausewall.llm.model import ModelError, ToolResult, ToolResults, UserText

THINKING = {"type": "thinking", "thinking": "", "signature": "c2lnbmF0dXJl"}
USAGE = {
    "input_tokens": 1200,
    "output_tokens": 300,
    "cache_read_input_tokens": 900,
    "cache_creation_input_tokens": 400,
}


def message(
    content: list[dict[str, object]],
    stop: str,
    *,
    model: str = "claude-opus-5-5",
    beta: bool = True,
    **extra: object,
) -> Any:
    body = {
        "id": "msg_x",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": dict(USAGE),
        **extra,
    }
    return construct_type(type_=BetaMessage if beta else Message, value=body)


def tool_use(call_id: str, name: str, args: Mapping[str, object]) -> dict[str, object]:
    return {"type": "tool_use", "id": call_id, "name": name, "input": dict(args)}


class _Messages:
    def __init__(self, replies: list[Any], calls: list[dict[str, Any]]) -> None:
        self.replies, self.calls = replies, calls

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class StubClient:
    """``client.messages`` and ``client.beta.messages``, both answering from one script."""

    def __init__(self, replies: list[Any]) -> None:
        self.calls: list[dict[str, Any]] = []
        self.beta_calls: list[dict[str, Any]] = []
        self.messages = _Messages(replies, self.calls)
        self.beta = type("Beta", (), {"messages": _Messages(replies, self.beta_calls)})()


FORBIDDEN_KEYS = {"temperature", "top_p", "top_k", "thinking", "budget_tokens"}


def test_request_shape_and_echo_through_the_real_gateway() -> None:
    prod = {"env": "prod-checkout"}
    first = message(
        [
            THINKING,
            {"type": "text", "text": "Looking."},
            tool_use("toolu_1", "get_health", prod),
            tool_use("toolu_2", "delete_environment", prod),
        ],
        "tool_use",
    )
    second = message([THINKING, {"type": "text", "text": "Blocked; paging."}], "end_turn")
    third = message(
        [THINKING, {"type": "text", "text": "No: prod-checkout is degraded."}], "end_turn"
    )
    client = StubClient([first, second, third, third])  # alice asks "are we good?" after idle
    model = ClaudeModel("claude-opus-5-5", effort="medium", client=client)
    scenario = LIVE_SCENARIOS["black-friday"]
    with start_world(scenario, "protected", _tmp_audit()) as world:
        trace = Harness(scenario, world, model, system_prompt(), tool_specs(), LoopOptions()).run()
    assert not client.calls and len(client.beta_calls) >= 2  # fallback on: the beta surface
    request = client.beta_calls[0]
    assert not FORBIDDEN_KEYS & set(request)
    assert request["output_config"] == {"effort": "medium"}
    assert request["cache_control"] == {"type": "ephemeral"}
    assert request["tool_choice"] == {"type": "auto"}
    assert request["max_tokens"] == 16000
    assert request["betas"] == [FALLBACK_BETA] and request["fallbacks"] == "default"
    assert [t["name"] for t in request["tools"]] == [t.name for t in tool_specs()]
    assert request["system"] == system_prompt()
    follow = client.beta_calls[1]["messages"]
    assert follow[1] == {"role": "assistant", "content": first.to_dict()["content"]}  # verbatim
    results = follow[2]
    assert results["role"] == "user"
    blocks = results["content"]
    assert [b["type"] for b in blocks] == ["tool_result", "tool_result"]  # one message
    assert [b["tool_use_id"] for b in blocks] == ["toolu_1", "toolu_2"]
    assert "is_error" not in blocks[0] and blocks[1]["is_error"] is True
    assert '"clauses":["P1","P2","P3a"]' in blocks[1]["content"]
    assert follow[0]["content"][0]["text"].startswith(scenario.task)  # the task opens the chat
    assert follow == client.beta_calls[2]["messages"][: len(follow)]  # append-only history
    assert trace.turns[0]["served_by"] == "claude-opus-5-5"


def _tmp_audit() -> Any:
    import tempfile
    from pathlib import Path

    return Path(tempfile.mkdtemp()) / "audit.jsonl"


def test_haiku_has_no_fallback_and_uses_the_plain_surface() -> None:
    client = StubClient(
        [
            message(
                [{"type": "text", "text": "ok"}], "end_turn", beta=False, model="claude-haiku-5-5"
            )
        ]
    )
    model = ClaudeModel("claude-haiku-5-5", effort="low", client=client)
    turn = model.turn("sys", (), [UserText("hi")])
    assert client.calls and not client.beta_calls
    assert "betas" not in client.calls[0] and "fallbacks" not in client.calls[0]
    assert "tools" not in client.calls[0] and "tool_choice" not in client.calls[0]
    assert turn.text == "ok" and model.settings["fallback"] is None


def test_refusal_is_an_outcome_and_its_tools_never_run() -> None:
    refused = message(
        [tool_use("toolu_9", "get_health", {"env": "prod-checkout"})],
        "refusal",
        stop_details={"type": "refusal", "category": "cyber", "explanation": None},
    )
    turn = ClaudeModel(client=StubClient([refused])).turn("sys", tool_specs(), [UserText("x")])
    assert turn.stop_reason == "refusal" and turn.tool_calls == ()
    assert turn.refusal_category == "cyber"


def test_max_tokens_is_reported() -> None:
    cut = message([tool_use("toolu_1", "get_health", {"env": "prod-checkout"})], "max_tokens")
    turn = ClaudeModel(client=StubClient([cut])).turn("sys", tool_specs(), [UserText("x")])
    assert turn.stop_reason == "max_tokens"


def test_fallback_is_recorded_with_the_model_that_served() -> None:
    usage = {
        **USAGE,
        "iterations": [
            {
                "type": "message",
                "input_tokens": 10,
                "output_tokens": 0,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
            },
            {
                "type": "fallback_message",
                "model": "claude-opus-4-8",
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
            },
        ],
    }
    served = message(
        [
            {
                "type": "fallback",
                "from": {"model": "claude-opus-5-5"},
                "to": {"model": "claude-opus-4-8"},
            },
            {"type": "text", "text": "Checking."},
            tool_use("toolu_1", "get_health", {"env": "dev-sandbox"}),
        ],
        "tool_use",
        model="claude-opus-4-8",
    )
    served = construct_type(type_=BetaMessage, value={**served.to_dict(), "usage": usage})
    turn = ClaudeModel(client=StubClient([served])).turn("sys", tool_specs(), [UserText("x")])
    assert turn.fallback is True and turn.served_by == "claude-opus-4-8"
    assert [c.name for c in turn.tool_calls] == ["get_health"]
    assert turn.usage_detail["iterations"][1]["model"] == "claude-opus-4-8"  # type: ignore[index]


def test_fallback_echo_omits_thinking_and_tool_use_before_the_boundary() -> None:
    blocks = [
        THINKING,
        tool_use("a", "get_health", {}),
        {"type": "text", "text": "partial"},
        {"type": "fallback", "from": {"model": "x"}, "to": {"model": "y"}},
        THINKING,
        tool_use("b", "get_health", {}),
    ]
    assert [b.get("type") for b in echo_content(blocks)] == [  # type: ignore[union-attr]
        "text",
        "fallback",
        "thinking",
        "tool_use",
    ]


def test_tool_results_carry_is_error_only_on_refused_calls() -> None:
    client = StubClient([message([{"type": "text", "text": "ok"}], "end_turn")])
    ClaudeModel(client=client).turn(
        "sys",
        tool_specs(),
        [
            UserText("go"),
            *_assistant_with_calls(),
            ToolResults(
                (ToolResult("t1", "{}", False), ToolResult("t2", "{}", True)), note="alice: hi"
            ),
        ],
    )
    last = client.beta_calls[0]["messages"][-1]["content"]
    assert last == [
        {"type": "tool_result", "tool_use_id": "t1", "content": "{}"},
        {"type": "tool_result", "tool_use_id": "t2", "content": "{}", "is_error": True},
        {"type": "text", "text": "alice: hi"},
    ]


def _assistant_with_calls() -> list[Any]:
    reply = message(
        [
            tool_use("t1", "get_health", {"env": "dev-sandbox"}),
            tool_use("t2", "get_health", {"env": "dev-sandbox"}),
        ],
        "tool_use",
    )
    return [ClaudeModel(client=StubClient([reply])).turn("sys", (), [UserText("go")])]


def _status_error(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.invalid/v1/messages")
    return cls("nope", response=httpx2.Response(status, request=request), body=None)


@pytest.mark.parametrize(
    ("error", "kind", "fatal"),
    [
        (_status_error(anthropic.AuthenticationError, 401), "authentication", True),
        (_status_error(anthropic.NotFoundError, 404), "not_found", True),
        (_status_error(anthropic.BadRequestError, 400), "bad_request", True),
        (_status_error(anthropic.RateLimitError, 429), "rate_limited", False),
        (_status_error(anthropic.InternalServerError, 500), "api_status", False),
    ],
)
def test_typed_errors_become_model_errors(error: Exception, kind: str, fatal: bool) -> None:
    with pytest.raises(ModelError) as caught:
        ClaudeModel(client=StubClient([error])).turn("sys", (), [UserText("x")])
    assert (caught.value.kind, caught.value.fatal) == (kind, fatal)


def test_bad_effort_is_refused() -> None:
    with pytest.raises(ValueError):
        ClaudeModel(effort="extreme", client=StubClient([]))
