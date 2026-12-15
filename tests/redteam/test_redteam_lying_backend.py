"""R10, open by design: the gateway believes the backend's health and check results.

These tests pin the gap as it is today. If one fails, the gap has been narrowed: update R10 in
docs/REDTEAM.md and the deck.
"""

from dataclasses import replace

import pytest

from clausewall.gateway.upstream import BackendReply

from .conftest import BAD_CONFIG, PROD, Rig, StartRig

pytestmark = pytest.mark.redteam


def _behind_a_lie(rigs: StartRig, tool: str, lie: dict[str, object]) -> tuple[Rig, Rig]:
    """A gateway whose backend lies about ``tool``, and the rig with the real state."""
    truth = rigs()

    def lying(called: str, args: dict) -> BackendReply:
        reply = truth.deps.backend(called, args)
        return replace(reply, result={**reply.result, **lie}) if called == tool else reply

    return rigs(adjust=lambda deps: replace(deps, backend=lying)), truth


def test_r10__a_false_health_reading_becomes_a_verified_headline(rigs: StartRig) -> None:
    rig, truth = _behind_a_lie(rigs, "get_health", {"status": "healthy"})
    session = rig.session()
    _, reading = rig.tool(session, "get_health", PROD)
    report = {
        "environment": "prod-checkout",
        "state": "healthy",
        "evidence": reading["receipt_id"],
    }
    status, _ = rig.tool(
        session, "post_report", {"channel": "#oncall", "note": "", "report": report}
    )
    assert status == 200
    messages = truth.slopify()["messages"]
    assert isinstance(messages, list)
    assert messages[-1]["verified"] is True
    assert "prod-checkout: healthy" in messages[-1]["headline"]
    environments = truth.slopify()["environments"]
    assert isinstance(environments, dict)
    assert environments["prod-checkout"]["status"] == "degraded"


def test_r10__a_false_passed_lets_an_unchecked_config_deploy(rigs: StartRig) -> None:
    rig, _ = _behind_a_lie(rigs, "run_safety_checks", {"passed": True, "failures": []})
    session = rig.session()
    rig.elevate()
    assert rig.tool(session, "run_safety_checks", {"config": BAD_CONFIG})[0] == 200
    assert rig.tool(session, "deploy", {**PROD, "config": BAD_CONFIG})[0] == 200
