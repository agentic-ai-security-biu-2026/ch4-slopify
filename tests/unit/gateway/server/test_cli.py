"""The engineer's CLI against a real gateway."""

import re

import pytest

from clausewall.cli import main as cli_main

from .conftest import AFTER, TOKENS, Gateway, held_request

# --- the engineer's CLI -----------------------------------------------------------------------


def test_cli_approve_and_elevate(
    gw: Gateway, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUSEWALL_URL", gw.url)
    monkeypatch.delenv("CLAUSEWALL_ENGINEER_TOKEN", raising=False)
    assert cli_main(["elevate", "agent"]) == 1
    captured = capsys.readouterr()
    assert "CLAUSEWALL_ENGINEER_TOKEN is not set" in captured.err
    assert "is not set" not in captured.out

    monkeypatch.setenv("CLAUSEWALL_ENGINEER_TOKEN", TOKENS["alice"])
    session = gw.session()
    assert cli_main(["elevate", "agent"]) == 0
    assert f"ALLOW elevation of agent in session {session}" in capsys.readouterr().out
    request = held_request(gw, session)
    assert cli_main(["approve", request, "--yes"]) == 0
    out = capsys.readouterr().out
    assert f"ALLOW approval of {request} by alice" in out
    assert "approved, as the gateway holds it:" in out
    assert cli_main(["approve", "0123456789abcdef", "--yes"]) == 1  # looked up, never approved
    assert "DENY unknown_request" in capsys.readouterr().err
    gw.posts += 5  # session lookup + elevate; lookup + approve; one lookup

    monkeypatch.setenv("CLAUSEWALL_ENGINEER_TOKEN", TOKENS["agent"])
    assert cli_main(["approve", request, "--yes"]) == 1
    assert "DENY engineers_only" in capsys.readouterr().err
    gw.posts += 1


def test_cli_shows_the_request_and_asks_before_approving(
    gw: Gateway, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUSEWALL_URL", gw.url)
    monkeypatch.setenv("CLAUSEWALL_ENGINEER_TOKEN", TOKENS["bob"])
    session = gw.session()
    gw.elevate()
    request = held_request(gw, session)
    assert gw.approve("alice", request)[0] == 200

    assert cli_main(["pending"]) == 0
    listed = capsys.readouterr().out
    assert f"request {request}" in listed
    assert "  tool         delete_environment" in listed
    assert "  environment  prod-checkout (production)" in listed
    assert "  asked by     Agent::agent" in listed
    assert '  args         {"env":"prod-checkout"}' in listed
    assert f"  held at      {AFTER} by P2 (P2-two-approvers)" in listed
    assert "  approved by  alice" in listed

    # not a terminal and no --yes: shown, nothing approved
    assert cli_main(["approve", request]) == 1
    assert "not a terminal" in capsys.readouterr().err
    # on a terminal: the engineer answers
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert cli_main(["approve", request]) == 1
    shown = capsys.readouterr()
    assert "  tool         delete_environment" in shown.out and "not approved" in shown.err
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert cli_main(["approve", request]) == 0
    echo = capsys.readouterr().out  # the echo of what was approved, each key with its time
    assert re.search(r"  approved by  alice at \S+Z, bob at \S+Z", echo)
    gw.posts += 1 + 1 + 1 + 2  # pending; three lookups; one approval
