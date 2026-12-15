"""Every POST that ends, however it ends, is on the record exactly once (raw sockets)."""

import json
import socket
import time
from collections.abc import Callable, Mapping
from dataclasses import replace

import pytest

from clausewall.gateway import app
from clausewall.gateway.pipeline import Deps
from clausewall.gateway.server import GatewayHandler

from .conftest import TOKENS, Gateway, StartGateway, last_decision

AUTH = f"Authorization: Bearer {TOKENS['agent']}\r\n".encode()
CALL = b"POST /sessions HTTP/1.1\r\n" + AUTH


def _raw(gateway: Gateway, request: bytes, *, stop_sending: bool = False) -> tuple[int, object]:
    host, _, port = gateway.url.removeprefix("http://").partition(":")
    with socket.create_connection((host, int(port)), timeout=10) as conn:
        conn.sendall(request)
        if stop_sending:
            conn.shutdown(socket.SHUT_WR)
        answer = b""
        while part := conn.recv(65536):
            answer += part
    gateway.posts += 1
    head, _, body = answer.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(body)


@pytest.mark.parametrize(
    "lengths",
    [
        b"Content-Length: " + b"9" * 5000 + b"\r\n",  # int() raises over 4300 digits: was a 500
        b"Content-Length: 00000002\r\n",
        b"Content-Length: -2\r\n",
        b"Content-Length: \xb2\r\n",
        b"Content-Length: 2\r\nContent-Length: 3\r\n",
        b"",
    ],
)
def test_a_length_that_is_not_one_small_number_is_bad_json(gw: Gateway, lengths: bytes) -> None:
    assert _raw(gw, CALL + lengths + b"\r\n{}") == (400, {"error": "bad_json"})
    assert (last_decision(gw)["reason"], last_decision(gw)["principal"]) == (
        "bad_json",
        "Agent::agent",
    )


def test_a_body_that_stops_early_is_never_read_as_whole(gw: Gateway) -> None:
    """``{}`` of an announced 50 bytes is valid JSON, but not what was announced."""
    request = CALL + b"Content-Length: 50\r\n\r\n{}"
    assert _raw(gw, request, stop_sending=True) == (400, {"error": "bad_json"})


@pytest.mark.parametrize("drip", [False, True])
def test_a_client_that_stalls_is_answered_on_the_record(
    gw: Gateway, monkeypatch: pytest.MonkeyPatch, drip: bool
) -> None:
    """The timeout covers the whole body: one byte at a time does not extend it."""
    monkeypatch.setattr(GatewayHandler, "timeout", 0.4)
    host, _, port = gw.url.removeprefix("http://").partition(":")
    with socket.create_connection((host, int(port)), timeout=10) as conn:
        conn.sendall(CALL + b"Content-Length: 5000\r\n\r\n{")
        started = time.monotonic()
        conn.settimeout(0.1)
        answer = b""
        while not answer and time.monotonic() - started < 5:
            try:
                answer = conn.recv(65536)
            except TimeoutError:
                if drip:
                    conn.sendall(b" ")
        assert time.monotonic() - started < 2
    gw.posts += 1
    assert answer.startswith(b"HTTP/1.0 400 ")
    assert last_decision(gw)["reason"] == "bad_json"


@pytest.mark.parametrize(
    ("request_bytes", "status"),
    [
        (b"POST /" + b"a" * 70_000 + b" HTTP/1.1\r\n\r\n", 414),
        (CALL + b"X: " + b"a" * 70_000 + b"\r\n\r\n", 431),
        (CALL + b"X: 1\r\n" * 200 + b"\r\n", 431),
        (b"POST /sessions HTTP/x.y\r\n\r\n", 400),
        (b"POST /sessions HTTP/2.0\r\n\r\n", 505),
        (b"POST /sessions\r\n\r\n", 400),
    ],
)
def test_a_post_that_is_not_valid_http_is_on_the_record(
    gw: Gateway, request_bytes: bytes, status: int
) -> None:
    assert _raw(gw, request_bytes) == (status, {"error": "bad_request"})
    line = last_decision(gw)
    assert (line["decision"], line["reason"], line["principal"]) == ("deny", "bad_request", None)


def test_other_methods_are_refused_and_are_no_posts(gw: Gateway) -> None:
    host, _, port = gw.url.removeprefix("http://").partition(":")
    with socket.create_connection((host, int(port)), timeout=10) as conn:
        conn.sendall(b"PUT /sessions HTTP/1.1\r\n\r\n")
        assert b" 501 " in conn.recv(65536).split(b"\r\n")[0]


def _raises(*_: object) -> None:
    raise ValueError("secret detail")


def test_an_unexpected_exception_is_a_deny_on_the_record(
    gw: Gateway, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(app.ENDPOINTS, "/sessions", _raises)  # type: ignore[arg-type]
    assert gw.post("/sessions", {}) == (500, {"ok": False, "error": "internal_error"})
    gw.posts += 1  # unlike audit_unavailable, this 500 has its line
    line = last_decision(gw)
    assert (line["decision"], line["reason"], line["principal"]) == (
        "deny",
        "internal_error",
        "Agent::agent",
    )
    assert "ValueError" in capsys.readouterr().err


def test_an_exception_after_the_decision_line_adds_no_second_one(gateways: StartGateway) -> None:
    class Fails:
        """Breaks, not with AuditError, on the line after the decision."""

        def __init__(self, deps: Deps) -> None:
            self.audit = deps.audit

        def append(self, event: Mapping[str, object]) -> dict[str, object]:
            if event["event"] == "session":
                raise ValueError("not an AuditError")
            return self.audit.append(event)

    adjust: Callable[[Deps], Deps] = lambda deps: replace(deps, audit=Fails(deps))  # noqa: E731
    gateway = gateways(adjust)
    assert gateway.post("/sessions", {})[0] == 500
    gateway.posts += 1
    gateway.unrecorded.add(str(last_decision(gateway)["receipt_id"]))
    assert last_decision(gateway)["decision"] == "allow"
