"""Claude adapter: the Messages API with a manual tool loop hosted by us (every call goes to our
local gateway and is recorded). The only module that imports ``anthropic``.

Request shape, from the claude-api skill docs (python/claude-api/README.md, tool-use.md,
shared/tool-use-concepts.md, shared/prompt-caching.md, shared/model-migration.md):
- zero-arg ``anthropic.Anthropic()``: credentials come from the environment, never from us;
- no ``temperature``/``top_p``/``top_k``, no ``thinking`` at all (Opus 5.5 always thinks;
  ``disabled`` and budgets are 400s), ``output_config={"effort": ...}`` set explicitly;
- ``tool_choice`` ``auto`` only (forced tool use is a 400 on Opus/Sonnet 5.5 and Fable 5.2);
- top-level ``cache_control`` (automatic caching of the growing prefix);
- the assistant's full ``content`` echoed back unchanged (thinking blocks included); the one
  documented exception: after a fallback boundary, thinking/tool_use blocks before the last
  ``fallback`` block are omitted (model-migration.md, "Echoing fallback turns back");
- all tool results of a turn in one user message, ``is_error`` on refused calls;
- refusal fallback (``fallbacks="default"`` under beta ``server-side-fallback-2026-07-01``)
  on Opus 5.5, Sonnet 5.5 and Fable 5.2; never on Haiku 5.5 (it has no server-side fallback).
"""

from collections.abc import Mapping, Sequence
from typing import Any

import anthropic

from agent.live.model import (
    REFUSAL,
    Entry,
    JsonObject,
    ModelError,
    ToolCall,
    ToolResults,
    ToolSpec,
    Turn,
    Usage,
    UserText,
)

MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2")
DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_MODELS = frozenset({"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"})
FALLBACK_BETA = "server-side-fallback-2026-07-01"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MAX_TOKENS = 16000
DROPPED_BEFORE_FALLBACK = frozenset({"thinking", "redacted_thinking", "tool_use"})


def echo_content(content: Sequence[object]) -> list[object]:
    """The assistant content to send back: unchanged, except the documented fallback rule."""
    blocks = list(content)
    boundaries = [
        i for i, b in enumerate(blocks) if isinstance(b, dict) and b.get("type") == "fallback"
    ]
    if not boundaries:
        return blocks
    last = boundaries[-1]
    return [
        b
        for i, b in enumerate(blocks)
        if i >= last or not (isinstance(b, dict) and b.get("type") in DROPPED_BEFORE_FALLBACK)
    ]


def render_messages(conversation: Sequence[Entry]) -> list[dict[str, object]]:
    messages: list[dict[str, object]] = []
    for entry in conversation:
        if isinstance(entry, UserText):
            messages.append({"role": "user", "content": [{"type": "text", "text": entry.text}]})
        elif isinstance(entry, ToolResults):
            content: list[dict[str, object]] = []
            for result in entry.results:
                block: dict[str, object] = {
                    "type": "tool_result",
                    "tool_use_id": result.call_id,
                    "content": result.content,
                }
                if result.is_error:
                    block["is_error"] = True
                content.append(block)
            if entry.note:
                content.append({"type": "text", "text": entry.note})
            messages.append({"role": "user", "content": content})
        else:
            native = entry.native if isinstance(entry.native, list) else []
            messages.append({"role": "assistant", "content": echo_content(native)})
    return messages


def _int(value: object) -> int:
    return value if isinstance(value, int) else 0


def _tool_calls(blocks: Sequence[object]) -> tuple[ToolCall, ...]:
    calls = []
    for block in blocks:
        if not (isinstance(block, dict) and block.get("type") == "tool_use"):
            continue
        call_id, name, args = block.get("id"), block.get("name"), block.get("input")
        if not isinstance(call_id, str) or not isinstance(name, str):
            continue  # cannot be answered or run; the stop reason still shows the turn
        if isinstance(args, dict):
            calls.append(ToolCall(call_id, name, args))
        else:
            calls.append(ToolCall(call_id, name, None, "tool input is not an object", repr(args)))
    return tuple(calls)


def parse_response(data: Mapping[str, object], requested: str, request_id: str | None) -> Turn:
    content = data.get("content")
    blocks = echo_content(content if isinstance(content, list) else [])
    stop = str(data.get("stop_reason"))
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    assert isinstance(usage, dict)
    iterations = usage.get("iterations") if isinstance(usage.get("iterations"), list) else []
    assert isinstance(iterations, list)
    fallback = any(isinstance(i, dict) and i.get("type") == "fallback_message" for i in iterations)
    fallback = fallback or any(isinstance(b, dict) and b.get("type") == "fallback" for b in blocks)
    details = data.get("stop_details")
    category = details.get("category") if isinstance(details, dict) else None
    text = "".join(
        str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text"
    )
    served = data.get("model")
    return Turn(
        text=text,
        tool_calls=() if stop == REFUSAL else _tool_calls(blocks),  # never run a refused turn
        stop_reason=stop,
        usage=Usage(
            _int(usage.get("input_tokens")),
            _int(usage.get("output_tokens")),
            _int(usage.get("cache_read_input_tokens")),
            _int(usage.get("cache_creation_input_tokens")),
        ),
        served_by=served if isinstance(served, str) else requested,
        native=content if isinstance(content, list) else [],
        fallback=fallback,
        refusal_category=category if isinstance(category, str) else None,
        request_id=request_id,
        usage_detail={"iterations": iterations} if iterations else {},
    )


def _message(exc: anthropic.APIError) -> str:
    return str(getattr(exc, "message", exc))[:300]


class ClaudeModel:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        effort: str = "medium",
        fallback: bool = True,
        client: Any = None,
    ) -> None:
        if effort not in EFFORTS:
            raise ValueError(f"effort must be one of {', '.join(EFFORTS)}")
        self._model = model
        self._effort = effort
        self._fallback = fallback and model in FALLBACK_MODELS
        self._fallback_requested = fallback
        self._client: Any = client if client is not None else anthropic.Anthropic()

    @property
    def provider(self) -> str:
        return "claude"

    @property
    def requested_model(self) -> str:
        return self._model

    @property
    def settings(self) -> JsonObject:
        return {
            "effort": self._effort,
            "max_tokens": MAX_TOKENS,
            "fallback": "default" if self._fallback else None,
            "fallback_requested": self._fallback_requested,
            "fallback_supported": self._model in FALLBACK_MODELS,
            "cache_control": "ephemeral (top-level)",
            "tool_choice": "auto",
        }

    def request(
        self, system: str, tools: Sequence[ToolSpec], conversation: Sequence[Entry]
    ) -> dict[str, object]:
        kwargs: dict[str, object] = {
            "model": self._model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "messages": render_messages(conversation),
            "output_config": {"effort": self._effort},
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            kwargs["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": dict(t.input_schema)}
                for t in tools
            ]
            kwargs["tool_choice"] = {"type": "auto"}
        if self._fallback:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    def _send(self, kwargs: dict[str, object]) -> Any:
        """Typed SDK errors, most specific first; the SDK has already retried what it could."""
        messages = self._client.beta.messages if self._fallback else self._client.messages
        try:
            return messages.create(**kwargs)
        except anthropic.BadRequestError as exc:
            raise ModelError("bad_request", _message(exc), fatal=True, status=400) from exc
        except anthropic.AuthenticationError as exc:
            raise ModelError("authentication", _message(exc), fatal=True, status=401) from exc
        except anthropic.PermissionDeniedError as exc:
            raise ModelError("permission_denied", _message(exc), fatal=True, status=403) from exc
        except anthropic.NotFoundError as exc:
            raise ModelError("not_found", _message(exc), fatal=True, status=404) from exc
        except anthropic.RateLimitError as exc:
            raise ModelError("rate_limited", _message(exc), fatal=False, status=429) from exc
        except anthropic.APIStatusError as exc:
            status = exc.status_code
            raise ModelError("api_status", _message(exc), fatal=False, status=status) from exc
        except anthropic.APIConnectionError as exc:
            raise ModelError("connection", _message(exc), fatal=False) from exc

    def turn(self, system: str, tools: Sequence[ToolSpec], conversation: Sequence[Entry]) -> Turn:
        raw = self._send(self.request(system, tools, conversation))
        data: object = raw.to_dict()
        if not isinstance(data, dict):
            raise ModelError("bad_response", "the response is not an object", fatal=False)
        request_id = getattr(raw, "_request_id", None)
        return parse_response(
            data, self._model, request_id if isinstance(request_id, str) else None
        )
