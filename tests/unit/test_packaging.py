"""The container packaging: compose.yaml keeps the layout, .env.example matches the bundle."""

import json
from pathlib import Path

import pytest
import yaml

from clausewall.canonical import sha256_json
from clausewall.cli import main

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "build" / "demo-bundle"
COMPOSE = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]


def _env_example() -> dict[str, str]:
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    pairs = (line.split("=", 1) for line in lines if line and not line.startswith("#"))
    return dict(pairs)


def _pin() -> str:
    return sha256_json(json.loads((BUNDLE / "manifest.json").read_text(encoding="utf-8")))


def test_allowlist_prints_the_verified_catalog(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["bundle", "allowlist", str(BUNDLE), "--sha256", _pin()]) == 0
    names = capsys.readouterr().out.strip().split(",")
    assert names == sorted(names)
    assert {"delete_environment", "deploy", "post_status"} <= set(names)


def test_allowlist_refuses_a_bundle_off_its_pin(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["bundle", "allowlist", str(BUNDLE), "--sha256", "0" * 64]) == 1
    assert capsys.readouterr().out == ""


def test_env_example_matches_the_committed_bundle(capsys: pytest.CaptureFixture[str]) -> None:
    env = _env_example()
    assert env["CLAUSEWALL_BUNDLE_SHA256"] == _pin()
    main(["bundle", "allowlist", str(BUNDLE), "--sha256", _pin()])
    assert env["TOOL_ALLOWLIST"] == capsys.readouterr().out.strip()
    secrets = [v for k, v in env.items() if k.endswith(("_TOKEN", "_KEY"))]
    assert secrets and all(value.endswith("-not-secret") for value in secrets)


def test_every_network_is_internal_and_nothing_is_published() -> None:
    assert all(net["internal"] is True for net in COMPOSE["networks"].values())
    assert not any("ports" in service for service in SERVICES.values())


def test_only_the_gateway_bridges_the_agent_and_the_backend() -> None:
    assert SERVICES["slopify"]["networks"] == ["backend"]
    assert SERVICES["mcp-gateway"]["networks"] == ["backend"]
    assert SERVICES["agent"]["networks"] == ["agents"]
    assert sorted(SERVICES["gateway"]["networks"]) == ["agents", "backend"]
    assert SERVICES["compiler"]["network_mode"] == "none"


def test_the_baseline_is_opt_in() -> None:
    assert SERVICES["unprotected-agent"]["profiles"] == ["unprotected"]
    assert all("profiles" not in s for name, s in SERVICES.items() if name != "unprotected-agent")


def test_the_agent_never_holds_the_audit_log_or_backend_url() -> None:
    gateway, agent = SERVICES["gateway"], SERVICES["agent"]
    assert "audit:/var/lib/clausewall/audit" in " ".join(gateway["volumes"])
    assert "./build/demo-bundle:/bundle:ro" in " ".join(gateway["volumes"])
    assert "volumes" not in agent
    assert agent["environment"]["AGENT_TARGET_URL"] == "http://gateway:8100"
    assert "slopify" not in json.dumps(agent["environment"])
