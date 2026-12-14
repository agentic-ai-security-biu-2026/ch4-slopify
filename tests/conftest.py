"""Fixtures shared by every test directory."""

import threading
from collections.abc import Callable, Iterator
from http.server import ThreadingHTTPServer

import pytest

from clausewall.canonical import utc_text
from clausewall.catalog import NAMESPACE, EntityUid
from clausewall.gateway.pending import held_record
from clausewall.gateway.pipeline import Deps, gateway_now
from clausewall.gateway.state import current_session, pending_request
from clausewall.signing import lab_key_path, load_private_key, sign_approval, sign_elevation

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
    lookup = _lookup(deps, engineer)
    return sign_approval(lookup, held_record(request_id, pending), load_private_key(path))


def _lookup(deps: Deps, engineer: str) -> dict[str, object]:
    """What ``POST /pending`` names for every signature: viewer, gateway time and bundle."""
    bundle = "" if deps.bundle is None else deps.bundle.sha256
    return {
        "viewer": engineer,
        "gateway_time": utc_text(gateway_now(deps)[0]),
        "bundle_sha256": bundle,
    }


def lab_elevation_signature(deps: Deps, principal: str, agent: object) -> dict[str, str] | None:
    """What a lab engineer's ``clausewall elevate`` sends as ``signature``: their lab key over
    the agent's current session under the gateway's bundle, at the gateway's time. None for an
    agent with no session or a principal with no lab key: the gateway then refuses it."""
    kind, _, engineer = principal.partition("::")
    path = lab_key_path(engineer)
    if kind != "Engineer" or not isinstance(agent, str) or not path.exists():
        return None
    uid = EntityUid(type=f"{NAMESPACE}::Agent", id=agent)
    session_id = current_session(deps.store.snapshot(), uid)
    if session_id is None:
        return None
    lookup = {**_lookup(deps, engineer), "agent": agent, "session_id": session_id}
    return sign_elevation(lookup, load_private_key(path))
