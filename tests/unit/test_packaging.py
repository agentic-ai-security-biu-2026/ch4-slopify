"""The container packaging: compose.yaml keeps the layout, .env.example matches the bundle."""

import json
from pathlib import Path

import pytest
import yaml

from clausewall.canonical import sha256_json
from clausewall.cli import main
from clausewall.signed_link import encode_key
from clausewall.signing import load_private_key, public_bytes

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
    # The one exception is the opt-in live view: its own network, a loopback-only port.
    nets = COMPOSE["networks"]
    assert all(net["internal"] is True for name, net in nets.items() if name != "view")
    assert not any("ports" in s for name, s in SERVICES.items() if name != "liveview")
    assert [name for name, s in SERVICES.items() if "view" in s.get("networks", [])] == ["liveview"]


def test_the_live_view_is_opt_in_read_only_and_off_the_agents_network() -> None:
    view = SERVICES["liveview"]
    assert view["profiles"] == ["view"]
    assert view["ports"] == ["127.0.0.1:8300:8300"]
    assert sorted(view["networks"]) == ["backend", "view"]
    # All mounts read only: the audit log, what the witness signed (its key is mounted elsewhere, in
    # the witness alone), and the signed bundle the sentences are checked against.
    assert view["volumes"] == [
        "audit:/var/lib/clausewall/audit:ro",
        "witness:/var/lib/clausewall/witness:ro",
        "./build/demo-bundle:/bundle:ro,z",
    ]
    assert "environment" not in view  # no secret key, no token
    command = view["command"]
    assert command[command.index("--witness-key") + 1].startswith("${CLAUSEWALL_WITNESS_PUBKEY:?")
    assert not any("KEY_FILE" in part or ".pem" in part for part in [*command, *view["volumes"]])
    assert "--slopify" in view["command"] and "http://slopify:8200" in view["command"]


def test_only_the_gateway_bridges_the_agent_and_the_backend() -> None:
    assert SERVICES["slopify"]["networks"] == ["backend", "probe"]
    assert SERVICES["mcp-gateway"]["networks"] == ["backend"]
    assert SERVICES["agent"]["networks"] == ["agents"]
    assert sorted(SERVICES["gateway"]["networks"]) == ["agents", "backend", "checker", "witness"]
    assert SERVICES["compiler"]["network_mode"] == "none"


def test_the_baseline_is_opt_in() -> None:
    assert SERVICES["unprotected-agent"]["profiles"] == ["unprotected"]
    opt_in = ("unprotected-agent", "liveview")
    assert all("profiles" not in s for name, s in SERVICES.items() if name not in opt_in)


def test_the_agent_never_holds_the_audit_log_or_backend_url() -> None:
    gateway, agent = SERVICES["gateway"], SERVICES["agent"]
    assert "audit:/var/lib/clausewall/audit" in " ".join(gateway["volumes"])
    # the log's signed anchors live on their own volume, so cutting the log leaves them intact
    assert "anchors:/var/lib/clausewall/anchors" in gateway["volumes"]
    anchor_path = gateway["environment"]["CLAUSEWALL_AUDIT_ANCHOR_PATH"]
    assert anchor_path == "/var/lib/clausewall/anchors/audit.jsonl.anchors"
    assert "anchors" in COMPOSE["volumes"]
    assert "./build/demo-bundle:/bundle:ro" in " ".join(gateway["volumes"])
    assert "volumes" not in agent
    assert agent["environment"]["AGENT_TARGET_URL"] == "http://gateway:8100"
    assert "slopify" not in json.dumps(agent["environment"])


def test_the_witness_is_apart_from_the_gateways_files_and_off_the_agents_network() -> None:
    witness, gateway = SERVICES["witness"], SERVICES["gateway"]
    assert witness["networks"] == ["witness"]
    on_it = {name for name, s in SERVICES.items() if "witness" in s.get("networks", [])}
    assert on_it == {"gateway", "witness"}
    assert witness["read_only"] is True and witness["cap_drop"] == ["ALL"]
    mounted = {v.split(":")[0] for v in gateway["volumes"]} & set(COMPOSE["volumes"])
    assert mounted == {"audit", "anchors"}
    assert not any(v.startswith(("audit:", "anchors:")) for v in witness["volumes"])
    assert gateway["depends_on"]["witness"] == {"condition": "service_healthy"}
    # each private key is mounted where it is used, and is not in the image every role shares
    assert "COPY lab/keys lab/keys" in (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_the_checker_asks_the_probes_and_the_agent_reaches_neither() -> None:
    checker, gateway = SERVICES["checker"], SERVICES["gateway"]
    assert checker["networks"] == ["checker", "probe"]
    joined = {
        net: {name for name, s in SERVICES.items() if net in s.get("networks", [])}
        for net in ("checker", "probe")
    }
    assert joined == {"checker": {"gateway", "checker"}, "probe": {"slopify", "checker"}}
    assert COMPOSE["networks"]["checker"] == COMPOSE["networks"]["probe"] == {"internal": True}
    assert checker["read_only"] is True and checker["cap_drop"] == ["ALL"]
    assert "/probe/" in checker["environment"]["CLAUSEWALL_CHECKER_PROBE_URL"]
    assert all(volume.endswith(":ro,z") for volume in checker["volumes"])  # its key and its rules
    assert gateway["depends_on"]["checker"] == {"condition": "service_healthy"}
    assert "checker.pem" not in " ".join(gateway["volumes"])  # the gateway holds no signing key


def test_env_example_names_matching_lab_keys() -> None:
    env = _env_example()
    for key_file, public in (
        ("GATEWAY_KEY_FILE", "CLAUSEWALL_GATEWAY_PUBKEY"),
        ("WITNESS_KEY_FILE", "CLAUSEWALL_WITNESS_PUBKEY"),
        ("CHECKER_KEY_FILE", "CLAUSEWALL_CHECKER_PUBKEY"),
    ):
        assert encode_key(public_bytes(load_private_key(ROOT / env[key_file]))) == env[public]
