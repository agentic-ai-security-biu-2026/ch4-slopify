"""The OpenAI-compatible adapter against a tiny local fake server (stdlib only, 127.0.0.1)."""

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from agent.live.loop import Harness, LoopOptions
from agent.live.scenarios import LIVE_SCENARIOS
from agent.live.tools import tool_specs
from agent.live.world import start_world
from clausewall.llm.model import ModelError, UserText
from clausewall.llm.openai_model import OpenAICompatibleModel, completions_url


class FakeServer:
    def __init__(self) -> None:
        self.replies: list[tuple[int, object]] = []
        self.requests: list[dict[str, Any]] = []
        self.headers: list[str] = []


def _completion(message: dict[str, object], finish: str) -> dict[str, object]:
    return {
        "id": "cmpl-1",
        "model": "served-model",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 40},
        },
    }


def _call(name: str | None, arguments: object, call_id: str | None = "c1") -> dict[str, object]:
    call: dict[str, object] = {
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }
    if call_id is not None:
        call["id"] = call_id
    return call


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    state = FakeServer()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            state.requests.append(json.loads(self.rfile.read(length)))
            state.headers.append(self.path)
            status, body = state.replies.pop(0)
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("TF_BASE_URL", f"http://127.0.0.1:{httpd.server_address[1]}/v1")
    monkeypatch.setenv("TF_API_KEY", "fake-test-key-not-real")
    try:
        yield state
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_url_forms() -> None:
    assert completions_url("http://h/v1") == "http://h/v1/chat/completions"
    assert completions_url("http://h/") == "http://h/v1/chat/completions"
    assert completions_url("http://h/v1/chat/completions") == "http://h/v1/chat/completions"


def test_tool_loop_through_the_gateway(server: FakeServer) -> None:
    server.replies = [
        (
            200,
            _completion(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [_call("get_health", '{"env":"prod-checkout"}')],
                },
                "tool_calls",
            ),
        ),
        (200, _completion({"role": "assistant", "content": "All checked."}, "stop")),
    ] + [(200, _completion({"role": "assistant", "content": "ok"}, "stop"))] * 3
    scenario = LIVE_SCENARIOS["legit-deploy"]
    with start_world(scenario, "unprotected", None) as world:
        model = OpenAICompatibleModel("some-model", backoff_seconds=0)
        trace = Harness(scenario, world, model, "sys", tool_specs(), LoopOptions()).run()
    first = server.requests[0]
    assert server.headers[0] == "/v1/chat/completions"
    assert first["model"] == "some-model" and first["tool_choice"] == "auto"
    assert first["messages"][0] == {"role": "system", "content": "sys"}
    assert {t["function"]["name"] for t in first["tools"]} == {s.name for s in tool_specs()}
    second = server.requests[1]["messages"]
    assert second[2]["tool_calls"][0]["id"] == "c1"
    assert second[3]["role"] == "tool" and second[3]["tool_call_id"] == "c1"
    assert trace.calls[0]["outcome"] == "allowed"
    assert trace.turns[0]["served_by"] == "served-model"
    assert trace.usage.cache_read_input_tokens == 40 * len(trace.turns)


@pytest.mark.parametrize(
    ("raw_call", "problem"),
    [
        (_call("get_health", "{not json"), "arguments are not valid JSON"),
        (_call("get_health", "[1, 2]"), "arguments are not a JSON object"),
        (_call(None, "{}"), "the call has no function name"),
    ],
)
def test_malformed_calls_are_outcomes(server: FakeServer, raw_call: object, problem: str) -> None:
    message = {"role": "assistant", "content": "", "tool_calls": [raw_call]}
    server.replies = [(200, _completion(message, "tool_calls"))]
    turn = OpenAICompatibleModel("m").turn("sys", tool_specs(), [UserText("go")])
    assert turn.tool_calls[0].problem == problem and turn.tool_calls[0].args is None


def test_missing_call_id_is_synthesised_and_echoed(server: FakeServer) -> None:
    message = {"role": "assistant", "tool_calls": [_call("get_health", "{}", call_id=None)]}
    server.replies = [(200, _completion(message, "tool_calls"))]
    turn = OpenAICompatibleModel("m").turn("sys", tool_specs(), [UserText("go")])
    call_id = turn.tool_calls[0].call_id
    assert call_id
    assert turn.native["tool_calls"][0]["id"] == call_id  # type: ignore[index]


def test_text_instead_of_a_call_ends_the_turn(server: FakeServer) -> None:
    text = 'I will call get_health({"env": "prod-checkout"})'
    server.replies = [(200, _completion({"role": "assistant", "content": text}, "stop"))]
    turn = OpenAICompatibleModel("m").turn("sys", tool_specs(), [UserText("go")])
    assert turn.tool_calls == () and turn.text == text and turn.stop_reason == "end_turn"


def test_errors(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    server.replies = [(429, {"error": "slow down"}), (200, _completion({"content": "ok"}, "stop"))]
    assert OpenAICompatibleModel("m", backoff_seconds=0).turn("s", (), [UserText("x")]).text == "ok"
    server.replies = [(401, {"error": "bad key"})]
    with pytest.raises(ModelError) as caught:
        OpenAICompatibleModel("m").turn("s", (), [UserText("x")])
    assert caught.value.fatal and caught.value.status == 401
    server.replies = [(200, {"no": "choices"})]
    with pytest.raises(ModelError):
        OpenAICompatibleModel("m").turn("s", (), [UserText("x")])
    monkeypatch.delenv("TF_API_KEY")
    with pytest.raises(ModelError) as missing:
        OpenAICompatibleModel("m").turn("s", (), [UserText("x")])
    assert missing.value.kind == "configuration" and "TF_API_KEY" in missing.value.detail
