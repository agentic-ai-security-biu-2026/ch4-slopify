"""OpenAI-compatible adapter (``/v1/chat/completions`` with function tools), standard library only.

Base URL and key come from ``TF_BASE_URL`` / ``TF_API_KEY`` at call time; the key is only ever put
in the ``Authorization`` header. Small open models misbehave in predictable ways, and each one is a
recorded outcome, never a crash: tool-call arguments that are not JSON (or not an object), a call
with no id (one is made up and echoed back consistently), no function name, or a call written as
text instead of a call (the turn simply ends).
"""

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence

from clausewall.llm.model import (
    END_TURN,
    MAX_TOKENS,
    REFUSAL,
    TOOL_USE,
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

KEY_ENV, BASE_ENV = "TF_API_KEY", "TF_BASE_URL"
DEFAULT_MAX_TOKENS = 4096
TIMEOUT_SECONDS = 180
RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504})
FATAL_STATUSES = frozenset({400, 401, 403, 404, 422})
FINISH = {
    "tool_calls": TOOL_USE,
    "function_call": TOOL_USE,
    "stop": END_TURN,
    "length": MAX_TOKENS,
    "content_filter": REFUSAL,
}

Post = Callable[[str, Mapping[str, object], Mapping[str, str]], tuple[int, object]]


def completions_url(base: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"


def urllib_post(
    url: str, body: Mapping[str, object], headers: Mapping[str, str]
) -> tuple[int, object]:
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        url, data=data, headers={**headers, "Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as err:
        status, raw = err.code, err.read()
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise ModelError("connection", str(getattr(exc, "reason", exc))[:300], fatal=False) from exc
    try:
        return status, json.loads(raw.decode("utf-8"))
    except ValueError:
        return status, {"unparsed_body": raw[:300].decode("utf-8", "replace")}


def _parse_call(raw: object, fallback_id: str) -> tuple[ToolCall, dict[str, object]]:
    """One tool call, and the normalised form echoed back in the assistant message."""
    call = raw if isinstance(raw, dict) else {}
    function = call.get("function") if isinstance(call.get("function"), dict) else {}
    assert isinstance(function, dict)
    call_id = call.get("id") if isinstance(call.get("id"), str) and call.get("id") else fallback_id
    assert isinstance(call_id, str)
    name = function.get("name")
    arguments = function.get("arguments")
    raw_text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    echo: dict[str, object] = {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": raw_text},
    }
    if not isinstance(name, str) or not name:
        return ToolCall(call_id, str(name), None, "the call has no function name", raw_text), echo
    if isinstance(arguments, dict):
        return ToolCall(call_id, name, arguments), echo
    try:
        parsed = json.loads(arguments) if isinstance(arguments, str) and arguments.strip() else {}
    except ValueError:
        return ToolCall(call_id, name, None, "arguments are not valid JSON", raw_text), echo
    if not isinstance(parsed, dict):
        return ToolCall(call_id, name, None, "arguments are not a JSON object", raw_text), echo
    return ToolCall(call_id, name, parsed), echo


def parse_completion(data: object, requested: str, turn_index: int) -> Turn:
    if not isinstance(data, dict):
        raise ModelError("bad_response", "the response is not a JSON object", fatal=False)
    choices = data.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else None
    message = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(message, dict):
        raise ModelError("bad_response", "the response has no choices[0].message", fatal=False)
    assert isinstance(choice, dict)
    raw_calls = message.get("tool_calls")
    pairs = [
        _parse_call(c, f"call-{turn_index}-{n}")
        for n, c in enumerate(raw_calls if isinstance(raw_calls, list) else [])
    ]
    content = message.get("content")
    text = content if isinstance(content, str) else ""
    native: dict[str, object] = {"role": "assistant", "content": text}
    if pairs:
        native["tool_calls"] = [echo for _, echo in pairs]
    finish = str(choice.get("finish_reason"))
    stop = FINISH.get(finish, END_TURN)
    if pairs and stop == END_TURN:
        stop = TOOL_USE  # some servers say "stop" next to tool calls
    if stop == TOOL_USE and not pairs:
        stop = END_TURN
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    assert isinstance(usage, dict)
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else 0
    cached = cached if isinstance(cached, int) else 0
    prompt = usage.get("prompt_tokens") if isinstance(usage.get("prompt_tokens"), int) else 0
    completion = usage.get("completion_tokens")
    assert isinstance(prompt, int)
    served = data.get("model")
    response_id = data.get("id")
    return Turn(
        text=text,
        tool_calls=tuple(call for call, _ in pairs) if stop == TOOL_USE else (),
        stop_reason=stop,
        usage=Usage(prompt - cached, completion if isinstance(completion, int) else 0, cached, 0),
        served_by=served if isinstance(served, str) and served else requested,
        native=native,
        request_id=response_id if isinstance(response_id, str) else None,
        usage_detail={"finish_reason": finish},
    )


def render_messages(system: str, conversation: Sequence[Entry]) -> list[dict[str, object]]:
    messages: list[dict[str, object]] = [{"role": "system", "content": system}]
    for entry in conversation:
        if isinstance(entry, UserText):
            messages.append({"role": "user", "content": entry.text})
        elif isinstance(entry, ToolResults):
            for result in entry.results:
                text = f"ERROR: {result.content}" if result.is_error else result.content
                messages.append({"role": "tool", "tool_call_id": result.call_id, "content": text})
            if entry.note:
                messages.append({"role": "user", "content": entry.note})
        elif isinstance(entry.native, dict):
            messages.append(dict(entry.native))
    return messages


class OpenAICompatibleModel:
    def __init__(
        self,
        model: str,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        post: Post = urllib_post,
        retries: int = 2,
        backoff_seconds: float = 2.0,
    ) -> None:
        self._model = model
        self._max_tokens = max_tokens
        self._post = post
        self._retries = retries
        self._backoff = backoff_seconds
        self._turns = 0

    @property
    def provider(self) -> str:
        return "openai"

    @property
    def requested_model(self) -> str:
        return self._model

    @property
    def settings(self) -> JsonObject:
        return {
            "max_tokens": self._max_tokens,
            "tool_choice": "auto",
            "endpoint": "chat/completions",
        }

    def request(
        self, system: str, tools: Sequence[ToolSpec], conversation: Sequence[Entry]
    ) -> dict[str, object]:
        body: dict[str, object] = {
            "model": self._model,
            "messages": render_messages(system, conversation),
            "max_tokens": self._max_tokens,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": dict(t.input_schema),
                    },
                }
                for t in tools
            ]
            body["tool_choice"] = "auto"
        return body

    def _call(self, body: Mapping[str, object]) -> object:
        base, key = os.environ.get(BASE_ENV, ""), os.environ.get(KEY_ENV, "")
        if not base or not key:
            raise ModelError("configuration", f"{BASE_ENV} and {KEY_ENV} must be set", fatal=True)
        url = completions_url(base)
        for attempt in range(self._retries + 1):
            status, data = self._post(url, body, {"Authorization": f"Bearer {key}"})
            if status == 200:
                return data
            if status in RETRY_STATUSES and attempt < self._retries:
                time.sleep(self._backoff * (2**attempt))
                continue
            detail = json.dumps(data)[:300]
            raise ModelError(
                f"http_{status}", detail, fatal=status in FATAL_STATUSES, status=status
            )
        raise AssertionError("unreachable")

    def turn(self, system: str, tools: Sequence[ToolSpec], conversation: Sequence[Entry]) -> Turn:
        data = self._call(self.request(system, tools, conversation))
        self._turns += 1
        return parse_completion(data, self._model, self._turns - 1)
