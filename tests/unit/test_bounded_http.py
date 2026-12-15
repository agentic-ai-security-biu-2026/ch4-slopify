"""What one client can hold of the servers (residual R9), over real sockets."""

import socket
import threading
import time
from collections.abc import Callable, Iterator

import pytest

from clausewall.bounded_http import MAX_CONNECTIONS, BoundedHandler, BoundedServer
from clausewall.checker import service as checker
from clausewall.signed_link import JsonHandler
from clausewall.witness import service as witness

from ..conftest import Serve
from ..slow_clients import BYTE, LINE, START, connect, dripping, healthz, held_for, is_cut

BODY = b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 1000\r\n\r\n"
WHOLE = START + b"\r\n"
CAP = 6


class Handler(JsonHandler):
    """Answers GET at once, ``/slow`` when the test says so; notes every body it read."""

    release: threading.Event
    bodies: list[bytes | None]

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/slow":
            self.release.wait(5)
        self.send_answer((200, b"{}"))

    def do_POST(self) -> None:  # noqa: N802
        self.bodies.append(self.read_body())
        self.send_answer((200, b"{}"))


def _eventually(check: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not check() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert check()


@pytest.fixture
def handler() -> Iterator[type[Handler]]:
    made = type("Made", (Handler,), {"release": threading.Event(), "bodies": []})
    yield made
    made.release.set()


@pytest.fixture
def server(handler: type[Handler]) -> BoundedServer:
    return BoundedServer(("127.0.0.1", 0), handler, per_host=CAP, total=CAP + 2)


@pytest.fixture
def url(server: BoundedServer, serve: Serve) -> str:
    return serve(server)


# --- time ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("drip", [BYTE, LINE], ids=["a byte at a time", "line after line"])
@pytest.mark.parametrize("start", [b"GE", START, BODY], ids=["request line", "headers", "body"])
def test_every_part_of_a_request_has_a_total_time_limit(
    url: str, handler: type[Handler], start: bytes, drip: bytes
) -> None:
    handler.head_seconds = 0.3
    handler.timeout = 0.3
    assert held_for(url, start, drip) < 1.5


def test_a_head_that_is_cut_off_is_never_answered_as_a_request(
    url: str, handler: type[Handler]
) -> None:
    handler.head_seconds = 0.2
    with connect(url, b"POST / HTTP/1.1\r\nContent-Length: 0\r\n") as sock:
        assert sock.recv(100) == b""
    assert handler.bodies == []


def test_keep_alive_does_not_start_a_new_allowance(url: str) -> None:
    with connect(url, WHOLE + WHOLE) as sock:
        reply = b""
        while part := sock.recv(4096):
            reply += part
    assert reply.count(b"200 OK") == 1


# --- connections --------------------------------------------------------------------------------


@pytest.mark.parametrize("start", [b"", START, BODY], ids=["silent", "headers", "body"])
def test_a_normal_request_is_answered_while_slow_ones_fill_every_place(
    server: BoundedServer, url: str, start: bytes
) -> None:
    with dripping(url, 3 * CAP, start):
        for _ in range(10):
            status, took = healthz(url)
            assert status == 200 and took < 2
            assert server.open_connections <= CAP
    _eventually(lambda: server.open_connections == 0)


def test_the_oldest_slow_client_goes_first(server: BoundedServer, url: str) -> None:
    socks = []
    for n in range(CAP + 2):
        socks.append(connect(url, START))
        _eventually(lambda n=n: server.open_connections == min(n + 1, CAP))  # type: ignore[misc]
    _eventually(lambda: [is_cut(sock) for sock in socks] == [True] * 2 + [False] * CAP)
    for sock in socks:
        sock.close()
    _eventually(lambda: server.open_connections == 0)


def test_requests_being_answered_keep_their_place_and_a_new_one_is_refused_at_once(
    server: BoundedServer, url: str, handler: type[Handler]
) -> None:
    before = threading.active_count()
    slow = [connect(url, WHOLE.replace(b"/healthz", b"/slow")) for _ in range(CAP)]
    _eventually(lambda: sum(not p.arriving for p in server._places.values()) == CAP)
    for _ in range(20):
        with connect(url) as refused:  # it sends nothing, and nobody waits for it
            assert refused.recv(100).startswith(b"HTTP/1.0 503 ")
    assert threading.active_count() == before + CAP  # no thread was started for them
    handler.release.set()
    for sock in slow:
        assert sock.recv(100).startswith(b"HTTP/1.0 200 ")
        sock.close()
    _eventually(lambda: server.open_connections == 0 and threading.active_count() == before)
    assert healthz(url)[0] == 200


def test_one_address_never_costs_another_its_place(server: BoundedServer) -> None:
    """Addresses as in the containers: the agent's, the engineer's and the health check's."""
    pairs: list[tuple[socket.socket, socket.socket]] = []

    def arrive(host: str) -> socket.socket:
        pairs.append(socket.socketpair())
        server.process_request(pairs[-1][1], (host, 1))
        return pairs[-1][0]

    engineer = arrive("10.0.0.2")
    agents = [arrive("10.0.0.9") for _ in range(3 * CAP)]
    health, other = arrive("127.0.0.1"), arrive("10.0.0.3")  # past the total: the busiest pays
    _eventually(lambda: server.open_connections == CAP + 2)
    assert not any(is_cut(sock) for sock in (engineer, health, other))
    assert sum(not is_cut(sock) for sock in agents) == CAP - 1
    for ours, _ in pairs:
        ours.close()
    _eventually(lambda: server.open_connections == 0)
    server.server_close()


def test_a_thread_that_cannot_start_gives_its_place_back(
    server: BoundedServer, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", _no_thread)
        with connect(url, WHOLE) as sock:
            _eventually(lambda: is_cut(sock))
    assert server.open_connections == 0
    assert healthz(url)[0] == 200


def _no_thread(self: threading.Thread) -> None:
    raise RuntimeError("can't start new thread")


# --- the witness and the checker ----------------------------------------------------------------


@pytest.mark.parametrize("service", [witness, checker])
def test_the_witness_and_the_checker_answer_while_slow_clients_fill_every_place(
    serve: Serve, service: object
) -> None:
    server = service.make_server("127.0.0.1", 0, None)  # type: ignore[attr-defined]
    assert isinstance(server, BoundedServer)
    url = serve(server)
    with dripping(url, MAX_CONNECTIONS + 10):
        status, took = healthz(url)
        assert status == 200 and took < 2
        assert server.open_connections <= MAX_CONNECTIONS
    _eventually(lambda: server.open_connections == 0)


def test_every_server_of_the_product_is_bounded() -> None:
    from clausewall.gateway.server import GatewayHandler, GatewayServer
    from clausewall.liveview.server import ViewHandler

    assert issubclass(GatewayServer, BoundedServer)
    for used in (GatewayHandler, ViewHandler, witness.WitnessHandler, checker.CheckerHandler):
        assert issubclass(used, BoundedHandler)
