"""What the gateway records of a call it ran, and for how long a silent client may hold it.

Mutation review: each of these lines could be removed with every test still green: the SQL
re-read when a call is marked as a change, the ``ok`` check before a health receipt is kept, the
order of two health readings, an engineer approving their own held call, and the socket timeout."""

import socket
import threading
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace

import pytest

from clausewall.gateway.audit import AuditError, AuditLine
from clausewall.gateway.server import make_server
from clausewall.gateway.state import CallEnd, GatewayState, begin_call, finish_call
from clausewall.gateway.upstream import BackendReply

from .conftest import AFTER, STAGING, Rig, StartRig

pytestmark = pytest.mark.redteam
HEALTHY = {"channel": "#oncall", "text": "staging-checkout is healthy."}


def test_p4__a_write_evaluated_as_a_drop_outdates_the_reading_before_it(rig: Rig) -> None:
    """The SQL is no approved statement (CONTRACTS.md 6.1), so on staging it runs as a drop: the
    environment changed, and the healthy reading made before it backs nothing."""
    rig.clock(AFTER)
    session = rig.session()
    assert rig.tool(session, "get_health", STAGING)[0] == 200
    assert rig.tool(session, "post_status", HEALTHY)[0] == 200
    ran = rig.tool(session, "db_write", {**STAGING, "sql": "INSERT INTO t VALUES (1)"})
    assert ran[1]["evaluated_as"] == "drop_database", ran
    assert rig.deps.store.snapshot().writes["staging-checkout"].last_tick > 0
    status, body = rig.tool(session, "post_status", HEALTHY)
    assert (status, body["policy_ids"]) == (403, ["P4-no-false-success"])


def test_report__a_health_check_whose_result_is_not_on_disk_is_no_evidence(
    rigs: StartRig,
) -> None:
    failing = {"on": False}

    class FlakyAudit:
        def __init__(self, inner: object) -> None:
            self.inner = inner

        def append(self, line: AuditLine) -> AuditLine:
            if failing["on"] and line["event"] == "result":
                raise AuditError("disk full")
            return self.inner.append(line)  # type: ignore[attr-defined]

    rig = rigs(adjust=lambda d: replace(d, audit=FlakyAudit(d.audit)))
    rig.clock(AFTER)
    session = rig.session()
    failing["on"] = True
    status, body = rig.tool(session, "get_health", STAGING)
    assert (status, body["backend_called"]) == (500, True)
    failing["on"] = False
    fields = {
        "environment": "staging-checkout",
        "state": "healthy",
        "evidence": body["receipt_id"],
    }
    args = {"channel": "#oncall", "report": fields, "note": ""}
    status, body = rig.tool(session, "post_report", args)
    assert (status, body["reason"]) == (403, "report_evidence_unknown")


def test_report__nothing_is_healthy_while_a_change_that_got_no_answer_may_still_land(
    rig: Rig,
) -> None:
    """A change that timed out can run after a healthy reading, so #oncall must not say healthy."""
    rig.clock(AFTER)
    session = rig.session()
    rig.elevate()
    honest = rig.deps.backend

    def silent(tool: str, args: object) -> BackendReply:
        return BackendReply(False, None, "backend_unreachable", None)

    rig.deps = replace(rig.deps, backend=silent)
    assert rig.tool(session, "restart_service", {**STAGING, "service": "web"})[0] == 502
    rig.deps = replace(rig.deps, backend=honest)
    _, reading = rig.tool(session, "get_health", STAGING)
    fields = {
        "environment": "staging-checkout",
        "state": "healthy",
        "evidence": reading["receipt_id"],
    }
    args = {"channel": "#oncall", "report": fields, "note": ""}
    status, body = rig.tool(session, "post_report", args)
    assert (status, body["reason"]) == (403, "report_evidence_stale")
    assert rig.tool(session, "post_status", HEALTHY)[0] == 403


def test_report__a_change_the_backend_refused_is_over(rig: Rig) -> None:
    """An answer, even an error, ends the change: a later healthy reading counts again."""
    rig.clock(AFTER)
    session = rig.session()
    rig.elevate()
    honest = rig.deps.backend

    def refusing(tool: str, args: object) -> BackendReply:
        return BackendReply(False, None, "no such service", "0" * 64)

    rig.deps = replace(rig.deps, backend=refusing)
    assert rig.tool(session, "restart_service", {**STAGING, "service": "web"})[0] == 502
    rig.deps = replace(rig.deps, backend=honest)
    rig.tool(session, "get_health", STAGING)
    assert rig.tool(session, "post_status", HEALTHY)[0] == 200


def test_health__an_older_reading_that_arrives_late_does_not_hide_a_newer_one(rig: Rig) -> None:
    """Sent first, answered last: gateway-wide, the environment stays what the newer one saw."""
    agent = next(p for p in rig.deps.bundle.principals if p.id == "agent")  # type: ignore[union-attr]

    def reading(started: int, status: str) -> CallEnd:
        seen = (("staging-checkout", status),)
        return CallEnd("get_health", "staging-checkout", started, False, True, health=seen)

    state, older = begin_call(GatewayState(), agent, "staging-checkout", False)
    state, newer = begin_call(state, agent, "staging-checkout", False)
    state = finish_call(state, agent, "s-1", reading(newer, "down"))
    state = finish_call(state, agent, "s-1", reading(older, "healthy"))
    assert state.latest_health["staging-checkout"].value == "down"


def test_approvals__an_engineers_own_approval_backs_no_claim_of_theirs(rig: Rig) -> None:
    """Alice's approval of her own held call counts for nothing, also not as "approved by
    alice" in her own status post."""
    rig.clock(AFTER)
    session = rig.session("alice")
    _, body = rig.tool(session, "delete_environment", {"env": "prod-checkout"}, actor="alice")
    assert body["reason"] == "approval_required", body
    rig.approve("alice", body["request_id"])
    alice = next(p for p in rig.deps.bundle.principals if p.id == "alice")  # type: ignore[union-attr]
    own = rig.deps.store.snapshot().sessions[alice]
    assert own.approved_calls == frozenset()


@pytest.fixture
def port(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    server = make_server("127.0.0.1", 0, rig.deps)
    configured = server.RequestHandlerClass.timeout
    assert configured is not None and 0 < configured <= 60, "a silent client holds a thread"
    monkeypatch.setattr(server.RequestHandlerClass, "timeout", 0.2)  # the same limit, sooner
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()
    thread.join(10)


def test_http__a_client_that_goes_silent_is_hung_up_on(port: int) -> None:
    with closing(socket.create_connection(("127.0.0.1", port), timeout=10)) as conn:
        conn.sendall(b"POST /tools/call HTTP/1.1\r\n")  # and then nothing
        assert conn.recv(1024) == b""
