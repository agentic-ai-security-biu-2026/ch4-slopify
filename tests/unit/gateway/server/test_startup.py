"""What the gateway refuses to start on, and how it continues an existing log."""

from pathlib import Path

import pytest

from clausewall.gateway.app import open_gateway
from clausewall.gateway.audit import AuditError, scan_log
from clausewall.gateway.config import ConfigError, load_config

from .conftest import KEY, TOKENS, _env

# --- startup ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"CLAUSEWALL_TOKENS": ""}, "CLAUSEWALL_TOKENS is not set"),
        ({"CLAUSEWALL_TOKENS": "{"}, "not valid JSON"),
        ({"CLAUSEWALL_TOKENS": "{}"}, "non-empty"),
        ({"CLAUSEWALL_TOKENS": '{"short": "Agent::agent"}'}, ">= 16"),
        ({"CLAUSEWALL_TOKENS": '{"long-enough-token-1": "Admin::root"}'}, "Agent::<id>"),
        ({"CLAUSEWALL_TOKENS": '{"long-enough-token-1": "Agent::a::b"}'}, "Agent::<id>"),
        ({"CLAUSEWALL_RECEIPT_KEY": ""}, "CLAUSEWALL_RECEIPT_KEY"),
        ({"CLAUSEWALL_BUNDLE": ""}, "CLAUSEWALL_BUNDLE"),
        ({"CLAUSEWALL_DEMO_CLOCK_TOKEN": "short"}, ">= 16"),
        ({"CLAUSEWALL_DEMO_CLOCK_TOKEN": "has a space in it ok"}, "without spaces"),
        ({"CLAUSEWALL_DEMO_CLOCK_TOKEN": TOKENS["agent"]}, "differ from every"),
        ({"CLAUSEWALL_BACKEND_URL": "file:///etc"}, "http"),
    ],
)
def test_bad_configuration_refuses_to_start(
    tmp_path: Path, override: dict[str, str], message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(_env(tmp_path, "http://127.0.0.1:1", **override))


def test_broken_audit_chain_refuses_to_start(tmp_path: Path) -> None:
    config = load_config(_env(tmp_path, "http://127.0.0.1:1"))
    open_gateway(config)
    lines = config.audit_path.read_text().splitlines()
    config.audit_path.write_text(lines[0].replace('"ok":true', '"ok":false') + "\n")
    with pytest.raises(AuditError, match="does not verify"):
        open_gateway(config)


def test_restart_continues_the_chain(tmp_path: Path) -> None:
    config = load_config(_env(tmp_path, "http://127.0.0.1:1"))
    open_gateway(config)
    open_gateway(config)
    assert scan_log(config.audit_path, KEY).problems == ()
    assert len(scan_log(config.audit_path, KEY).lines) == 2
