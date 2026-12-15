"""A flooding agent, over real sockets: it is told to wait, the log stays short and complete, and
engineers work on."""

import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace

import pytest

from clausewall.gateway import rate_limit
from clausewall.gateway.audit import AuditLine
from clausewall.gateway.pipeline import Deps
from clausewall.gateway.rate_limit import RateLimiter

from .conftest import CLOCK_TOKEN, DELETE, TOKENS, Gateway, StartGateway, held_request, send

MORE = re.compile(r"rate_limited \((\d+) more refused\)")
LIMIT = 20


def _eventually(check: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not check() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert check()


def _recorded(lines: tuple[AuditLine, ...], principal: str | None) -> int:
    """How many POSTs by ``principal`` the log accounts for: one per decision line, or as many as
    the line says were refused without one."""
    reasons = [
        str(line["reason"])
        for line in lines
        if line["event"] == "decision" and line["principal"] == principal
    ]
    return sum(int(m[1]) if (m := MORE.fullmatch(r)) else 1 for r in reasons)


class _Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def limited(gateways: StartGateway, clock: _Clock) -> Gateway:
    def adjust(deps: Deps) -> Deps:
        return replace(deps, limiter=RateLimiter(LIMIT, clock))

    return gateways(adjust)


def test_the_default_limit_comes_from_the_configuration(gateways: StartGateway) -> None:
    gateway = gateways(CLAUSEWALL_POSTS_PER_MINUTE="1")
    assert gateway.post("/sessions", {})[0] == 200
    status, body = gateway.post("/sessions", {})
    assert (status, body["error"]) == (429, "rate_limited")
    assert 1 <= int(str(body["retry_after_seconds"])) <= rate_limit.WINDOW_SECONDS


@pytest.mark.parametrize("token", ["agent", None], ids=["own token", "no token"])
def test_engineers_approve_while_the_agent_floods(
    limited: Gateway, clock: _Clock, token: str | None
) -> None:
    session = limited.session()
    limited.elevate()
    request = held_request(limited, session)
    headers = {} if token is None else {"Authorization": f"Bearer {TOKENS[token]}"}
    stop, sent, statuses = threading.Event(), [], set()

    def flood() -> None:
        while not stop.is_set():
            statuses.add(send(limited.url, "/tools/call", b"{}", headers)[0])
            sent.append(1)

    threads = [threading.Thread(target=flood) for _ in range(8)]
    for thread in threads:
        thread.start()
    try:
        _eventually(lambda: len(sent) > 200)
        assert [limited.approve(name, request)[0] for name in ("alice", "bob")] == [200, 200]
        assert limited.post("/pending", {}, actor="bob")[0] == 200
    finally:
        stop.set()
        for thread in threads:
            thread.join()
    assert 429 in statuses
    clock.now = rate_limit.WINDOW_SECONDS  # the server records the count by itself
    principal = None if token is None else "Agent::agent"
    earlier = 0 if token is None else 2  # its session and the held call
    _eventually(lambda: _recorded(limited.lines(), principal) == len(sent) + earlier)
    flooded = [x for x in limited.lines() if x["principal"] == principal and x["tool"] is None]
    assert len(flooded) <= LIMIT + 2 + 1  # the limit, two lines of refusals, the session's line

    assert limited.tool(session, *DELETE)[0] == 200  # both approvals count, in the next window
    limited.posts = sum(x["event"] == "decision" for x in limited.lines())


def test_a_refusal_says_when_to_come_back_and_is_the_first_on_record(limited: Gateway) -> None:
    for _ in range(LIMIT + 3):
        status, body = limited.post("/nowhere", {})
    assert (status, body) == (429, {"error": "rate_limited", "retry_after_seconds": 60})
    reasons = [x["reason"] for x in limited.lines() if x["event"] == "decision"]
    assert reasons == ["not_found"] * LIMIT + ["rate_limited"]
    limited.posts = len(reasons)


def test_every_path_and_caller_is_limited(limited: Gateway) -> None:
    """Malformed requests and bad tokens share one allowance; the operator has its own."""
    for _ in range(LIMIT + 1):
        status, _ = limited.clock("not a time")
    assert status == 429
    for _ in range(LIMIT + 1):
        status, _ = send(limited.url, "/demo/clock", b"{}", {"Authorization": "Bearer nope"})
    assert status == 429
    assert limited.post("/sessions", {})[0] == 200
    assert CLOCK_TOKEN not in str(limited.lines())
    limited.posts = sum(x["event"] == "decision" for x in limited.lines())


def test_closing_the_server_records_the_open_window(limited: Gateway) -> None:
    from clausewall.gateway.app import record_refusals

    for _ in range(LIMIT + 5):
        limited.post("/nowhere", {})
    record_refusals(limited.deps, everything=True)  # what ``server_close`` does
    assert _recorded(limited.lines(), "Agent::agent") == LIMIT + 5
    limited.posts = LIMIT + 2
