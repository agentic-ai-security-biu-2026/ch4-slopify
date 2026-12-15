"""Residual R9 at the real gateway: clients that never finish a request hold nobody up."""

import pytest

from clausewall.gateway.server import GatewayHandler

from ....slow_clients import BYTE, LINE, START, dripping, healthz, held_for
from .conftest import DELETE, TOKENS, Gateway, held_request

POST = f"POST /tools/call HTTP/1.1\r\nAuthorization: Bearer {TOKENS['agent']}\r\n".encode()


@pytest.mark.parametrize("drip", [BYTE, LINE], ids=["a byte at a time", "line after line"])
def test_the_whole_head_must_arrive_in_time(
    gw: Gateway, monkeypatch: pytest.MonkeyPatch, drip: bytes
) -> None:
    monkeypatch.setattr(GatewayHandler, "head_seconds", 0.3, raising=False)
    monkeypatch.setattr(GatewayHandler, "timeout", 0.5)
    assert held_for(gw.url, START, drip) < 1.5
    assert held_for(gw.url, POST, drip) < 1.5  # no whole head, no request: no audit line


def test_engineers_approve_while_the_agent_holds_connections_open(gw: Gateway) -> None:
    """All from one address, as in local mode: the worst case. More clients than the gateway has
    places, each back as soon as it is cut off."""
    session = gw.session()
    gw.elevate()
    request = held_request(gw, session)
    with dripping(gw.url, 80):
        for _ in range(5):
            status, took = healthz(gw.url)
            assert status == 200 and took < 2
        assert [gw.approve(name, request)[0] for name in ("alice", "bob")] == [200, 200]
        assert gw.tool(session, *DELETE)[0] == 200
