"""The HTTP server under the gateway, the witness, the checker and the live view (stdlib), with
bounds on what one client can hold (residual R9).

- **Time.** The request line and headers must arrive whole within ``head_seconds`` (or within
  ``timeout``, if shorter), the body within ``timeout``: all told, not per packet. A connection
  carries one request, so keep-alive never starts a new allowance.
- **Connections.** At most ``MAX_CONNECTIONS`` are open, and ``per_host`` from one address. When a
  new one finds no place, the oldest that has not yet sent its whole request is hung up on: one of
  the same address if that is what is full, else one of the address that holds the most. So clients
  that dawdle push each other out, not the request that arrives whole at once. If every place is
  taken by a request being answered, the new connection is sent a 503 and closed, without a thread
  and without waiting for its client.

What still gets through: a client that opens connections faster than a normal request arrives can
push out that request too, if both come from one address; and whole, valid requests are not
bounded here (the gateway counts those per caller, ``clausewall.gateway.rate_limit``)."""

import io
import socket
import sys
import threading
import time
from collections import Counter
from collections.abc import Buffer
from contextlib import suppress
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar

HEAD_SECONDS = 10.0
MAX_CONNECTIONS = 128
MAX_PER_HOST = 64
_BUSY = b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"


@dataclass(eq=False)
class Place:
    """One open connection. Changes only under its server's lock."""

    host: str
    sock: socket.socket
    arriving: bool = True  # its request is not whole yet: it may be hung up on
    cut: bool = False


class _Incoming(io.RawIOBase):
    """What a client sends, readable until ``deadline``. Reading past it, or from a connection the
    server has hung up on, raises TimeoutError: a cut request never looks like a finished one."""

    def __init__(self, place: Place) -> None:
        self.deadline = 0.0
        self._place = place

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Buffer) -> int:
        sock, left = self._place.sock, self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the request did not arrive in time")
        for_replies = sock.gettimeout()
        sock.settimeout(left)
        try:
            size = sock.recv_into(buffer)
        finally:
            sock.settimeout(for_replies)
        if self._place.cut:
            raise TimeoutError("hung up on")
        return size


class BoundedHandler(BaseHTTPRequestHandler):
    """One request per connection. ``timeout`` bounds the body, and then the reply."""

    timeout: ClassVar[float] = HEAD_SECONDS
    head_seconds = HEAD_SECONDS
    server: Any  # a BoundedServer; a test may run a handler on a bare socket

    def setup(self) -> None:
        super().setup()
        self.rfile.close()
        known = self.server.place(self.request) if isinstance(self.server, BoundedServer) else None
        self._place = known or Place(str(self.client_address[0]), self.request)
        self._incoming = _Incoming(self._place)
        self.rfile = io.BufferedReader(self._incoming)

    def handle(self) -> None:
        self.close_connection = True
        self._incoming.deadline = time.monotonic() + min(self.head_seconds, self.timeout)
        self.handle_one_request()

    def parse_request(self) -> bool:
        parsed = super().parse_request()
        if parsed and self.command != "POST":  # no body to wait for
            self._arrived()
        return parsed

    def read_exactly(self, size: int) -> bytes | None:
        """``size`` bytes of the request's body within ``timeout``; None if they do not come."""
        self._incoming.deadline = time.monotonic() + self.timeout
        try:
            body = self.rfile.read(size)
            self._arrived()
        except OSError:  # a timeout or a reset
            return None
        return body if len(body) == size else None

    def _arrived(self) -> None:
        """The request is whole: from now on it keeps its place. Raises TimeoutError if the server
        has already hung up."""
        if isinstance(self.server, BoundedServer):
            self.server.arrived(self._place)


class BoundedServer(ThreadingHTTPServer):
    request_queue_size = MAX_CONNECTIONS  # the default, 5, makes clients wait a second to retry

    def __init__(
        self,
        address: tuple[str, int],
        handler: type[BoundedHandler],
        per_host: int = MAX_PER_HOST,
        total: int = MAX_CONNECTIONS,
    ) -> None:
        self._per_host, self._total = per_host, total
        self._lock = threading.Lock()
        self._places: dict[socket.socket, Place] = {}  # oldest first
        super().__init__(address, handler)

    @property
    def open_connections(self) -> int:
        with self._lock:
            return len(self._places)

    def place(self, request: socket.socket) -> Place | None:
        with self._lock:
            return self._places.get(request)

    def arrived(self, place: Place) -> None:
        with self._lock:
            if place.cut:
                raise TimeoutError("hung up on")
            place.arriving = False

    def process_request(self, request: Any, client_address: Any) -> None:
        """In the accept loop, so nothing here waits for a client."""
        host = str(client_address[0])
        with self._lock:
            admitted = self._make_room(host)
            if admitted:
                self._places[request] = Place(host, request)
        if admitted:
            return super().process_request(request, client_address)
        with suppress(OSError):
            request.setblocking(False)
            request.send(_BUSY)
        self.shutdown_request(request)

    def shutdown_request(self, request: Any) -> None:
        """Called once for every accepted connection, however its request ended."""
        with self._lock:
            self._places.pop(request, None)
        super().shutdown_request(request)

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exception(), ConnectionError):  # the client left: nothing to report
            super().handle_error(request, client_address)

    def _make_room(self, host: str) -> bool:
        """Whether a connection from ``host`` may come in, after hanging up on one if need be."""
        held = Counter(place.host for place in self._places.values())
        arriving = [place for place in self._places.values() if place.arriving]
        if held[host] >= self._per_host:
            arriving = [place for place in arriving if place.host == host]
        elif len(self._places) < self._total:
            return True
        if not arriving:
            return False
        oldest = max(arriving, key=lambda place: held[place.host])  # the first of the busiest
        oldest.cut = True
        del self._places[oldest.sock]
        with suppress(OSError):
            oldest.sock.shutdown(socket.SHUT_RDWR)  # wakes its thread, which then ends
        return True
