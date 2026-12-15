"""Clients that open connections and never finish a request, for the tests of every server."""

import http.client
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from urllib.parse import urlsplit

START = b"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: keep-alive\r\n"
# What each client repeats for as long as the server lets it.
BYTE, LINE = b"x", b"X-A: b\r\n"


def connect(url: str, sent: bytes = b"") -> socket.socket:
    parts = urlsplit(url)
    sock = socket.create_connection((parts.hostname or "", parts.port or 0), timeout=5)
    sock.sendall(sent)
    return sock


def is_cut(sock: socket.socket) -> bool:
    """Whether the server has hung up (a reply it sent first counts as hanging up too)."""
    sock.settimeout(0.001)
    try:
        sock.recv(4096)
    except TimeoutError:
        return False
    except OSError:
        return True
    return True


@contextmanager
def dripping(url: str, count: int, start: bytes = START, drip: bytes = BYTE) -> Iterator[None]:
    """``count`` clients that each send ``drip`` every 20 ms, and connect again when cut off."""
    stop = threading.Event()
    socks = [connect(url, start) for _ in range(count)]

    def run() -> None:
        while not stop.wait(0.02):
            for n, sock in enumerate(socks):
                try:
                    sock.sendall(drip)
                except OSError:
                    sock.close()
                    with suppress(OSError):
                        socks[n] = connect(url, start)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(5)
        for sock in socks:
            sock.close()


def healthz(url: str) -> tuple[int, float]:
    """The status of one normal request, and how long it took."""
    parts = urlsplit(url)
    started = time.monotonic()
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=5)
    try:
        conn.request("GET", "/healthz")
        status = conn.getresponse().status
    finally:
        conn.close()
    return status, time.monotonic() - started


def held_for(url: str, start: bytes = START, drip: bytes = BYTE, at_most: float = 3) -> float:
    """How long the server keeps one dripping client."""
    started = time.monotonic()
    with connect(url, start) as sock:
        while not is_cut(sock) and time.monotonic() - started < at_most:
            with suppress(OSError):
                sock.sendall(drip)
            time.sleep(0.02)
    return time.monotonic() - started
