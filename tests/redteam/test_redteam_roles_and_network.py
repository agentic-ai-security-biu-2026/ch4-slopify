"""Roles and network layout: an agent token is never an approver, and the agent's network
reaches the gateway only (docs/CONTRACTS.md section 1).

The network tests read compose.yaml, so they prove what the stack declares, not what a running
stack does; the live probe from the agent's container stays in the demo.
"""

from typing import Any, cast

import pytest
import yaml

from .conftest import PROD, ROOT, Rig

pytestmark = pytest.mark.redteam


def test_approvals__the_agent_cannot_approve_its_own_held_call(rig: Rig) -> None:
    """P2: approving is an engineer's act. The agent's own approval is refused, is on the record,
    and the call stays held."""
    session = rig.session()
    rig.elevate()
    request = rig.held(session)
    for _ in range(2):
        status, body = rig.approve("agent", request)
        assert (status, body["decision"]) == (403, "deny")
        line = rig.last_decision()
        assert (line["principal"], line["decision"]) == ("Agent::agent", "deny")
    assert rig.tool(session, "delete_environment", PROD)[1]["reason"] == "approval_required"
    assert rig.slopify()["destructive_ops"] == 0


def _compose() -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast("dict[str, Any]", loaded)


def _on(service: dict[str, Any]) -> set[str]:
    return set(service.get("networks", []))


def test_network__the_agent_reaches_the_gateway_and_nothing_else() -> None:
    services = _compose()["services"]
    assert _on(services["agent"]) == {"agents"}  # not on backend: Slopify does not resolve
    assert _on(services["slopify"]) == {"backend", "probe"}
    assert _on(services["mcp-gateway"]) == {"backend"}
    assert _on(services["gateway"]) == {"backend", "agents", "witness", "checker"}
    assert _on(services["witness"]) == {"witness"}  # the agent cannot reach the audit witness
    assert _on(services["checker"]) == {"checker", "probe"}  # nor the checker or the probes
    on_agents = {name for name, service in services.items() if "agents" in _on(service)}
    assert on_agents == {"gateway", "agent"}


def test_network__the_working_networks_are_internal() -> None:
    networks = _compose()["networks"]
    for name in ("witness", "checker", "probe"):
        assert networks[name]["internal"] is True
    assert networks["backend"]["internal"] is True
    assert networks["agents"]["internal"] is True


def test_network__only_the_live_view_publishes_a_port_and_only_on_loopback() -> None:
    services = _compose()["services"]
    for name, service in services.items():
        ports = [str(port) for port in service.get("ports", [])]
        if name == "liveview":
            assert ports
            assert all(port.startswith("127.0.0.1:") for port in ports)
            assert "agents" not in _on(service)  # the agent has no path to the view
        else:
            assert ports == [], f"{name} publishes {ports}"
