"""The bounded exchange and the small server the witness and the checker share."""

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from clausewall import signed_link
from clausewall.gateway import upstream
from clausewall.signed_link import JsonHandler, LinkError, exchange, signature_problem
from clausewall.signing import public_bytes, sign

from ..witness_lab import WITNESS_KEY


@contextmanager
def hostile(answer: bytes, at_once: int, close: bool = False) -> Iterator[str]:
    """A peer that sends ``at_once`` bytes of ``answer``, then one every 50 ms or hangs up."""
    stop = threading.Event()
    with socket.create_server(("127.0.0.1", 0)) as server:

        def run() -> None:
            conn, _ = server.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(answer[:at_once])
                for byte in b"" if close else answer[at_once:]:
                    if stop.wait(0.05):
                        return
                    try:
                        conn.sendall(bytes([byte]))
                    except OSError:
                        return

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{server.getsockname()[1]}/"
        stop.set()
        thread.join(2)


def _answer(version: str, length: int = 100) -> tuple[bytes, int]:
    head = f"HTTP/{version} 200 OK\r\nContent-Length: {length}\r\n\r\n".encode()
    return head + b"x" * length, len(head)


@pytest.mark.parametrize("version", ["1.0", "1.1"])
def test_a_body_sent_a_byte_at_a_time_is_cut_off(version: str) -> None:
    answer, head = _answer(version)
    with hostile(answer, head) as url:
        started = time.monotonic()
        with pytest.raises(LinkError):
            exchange("GET", url, None, 0.4)
        assert time.monotonic() - started < 1.5


def test_a_backend_that_answers_a_byte_at_a_time_does_not_hold_a_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(upstream, "BACKEND_TIMEOUT_SECONDS", 0.4)
    answer, head = _answer("1.0")
    with hostile(answer, head) as url:
        started = time.monotonic()
        reply = upstream.backend_caller(url.rstrip("/"))("get_health", {"env": "dev-sandbox"})
        assert (reply.ok, reply.error) == (False, "backend_unreachable")
        assert time.monotonic() - started < 1.5


@pytest.mark.parametrize("version", ["1.0", "1.1"])
def test_a_body_shorter_than_announced_is_no_answer(version: str) -> None:
    answer, head = _answer(version)
    with hostile(answer, head + 5, close=True) as url, pytest.raises(LinkError):
        exchange("GET", url, None, 1.0)


def test_a_question_sent_a_byte_at_a_time_does_not_hold_a_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(JsonHandler, "timeout", 0.4)
    read: list[bytes | None] = []

    class Handler(JsonHandler):
        def do_POST(self) -> None:  # noqa: N802
            read.append(self.read_body())

    ours, theirs = socket.socketpair()
    thread = threading.Thread(target=Handler, args=(theirs, ("", 0), None), daemon=True)
    thread.start()
    started = time.monotonic()
    ours.sendall(b"POST / HTTP/1.0\r\nContent-Length: 1000\r\n\r\n")
    while thread.is_alive() and time.monotonic() - started < 3:
        try:
            ours.sendall(b"x")
        except OSError:
            break
        time.sleep(0.05)
    thread.join(2)
    ours.close()
    assert read == [None]
    assert time.monotonic() - started < 1.5


def test_a_signature_carries_nothing_beside_itself() -> None:
    """Only the payload is signed: text beside the signature would reach the audit log."""
    payload = {"a": 1}
    signature = sign(WITNESS_KEY, payload)
    public = public_bytes(WITNESS_KEY)
    assert signature_problem(public, "witness", payload, signature) is None
    assert signature_problem(public, "witness", payload, {**signature, "note": "x"}) is not None
    assert signed_link.MAX_ANSWER_BYTES < signed_link.MAX_BODY_BYTES


def test_a_content_length_of_thousands_of_digits_is_no_length() -> None:
    handler = JsonHandler.__new__(JsonHandler)
    handler.headers = {"Content-Length": "9" * 5000}  # type: ignore[assignment]
    assert handler.read_body() is None
