"""Fixtures shared by every test directory."""

import threading
from collections.abc import Callable, Iterator
from http.server import ThreadingHTTPServer

import pytest

from clausewall.canonical import utc_text
from clausewall.gateway.pending import held_record
from clausewall.gateway.pipeline import Deps, gateway_now
from clausewall.gateway.state import pending_request
from clausewall.signing import lab_key_path, load_private_key, sign_approval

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


def lab_signature(deps: Deps, principal: str, request_id: object) -> dict[str, str] | None:
    """What a lab engineer's ``clausewall approve`` sends as ``signature``: their lab key over
    the held call as the gateway holds it, at the gateway's time. None for an unknown request or
    a principal with no lab key (an agent): the gateway then refuses the approval as unsigned."""
    kind, _, engineer = principal.partition("::")
    pending = (
        pending_request(deps.store.snapshot(), request_id) if isinstance(request_id, str) else None
    )
    path = lab_key_path(engineer)
    if kind != "Engineer" or pending is None or not path.exists():
        return None
    lookup = {"viewer": engineer, "gateway_time": utc_text(gateway_now(deps)[0])}
    return sign_approval(lookup, held_record(request_id, pending), load_private_key(path))
