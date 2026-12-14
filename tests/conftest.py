"""Fixtures shared by every test directory."""

import threading
from collections.abc import Callable, Iterator
from http.server import ThreadingHTTPServer

import pytest

Serve = Callable[[ThreadingHTTPServer], str]


@pytest.fixture
def serve() -> Iterator[Serve]:
    """Run HTTP servers (bound to 127.0.0.1, port 0) on background threads; return each base URL.
    Every server is shut down and closed at teardown."""
    started: list[ThreadingHTTPServer] = []

    def start(server: ThreadingHTTPServer) -> str:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        started.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server in reversed(started):
        server.shutdown()
        server.server_close()
