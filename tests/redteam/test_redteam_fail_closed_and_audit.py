"""Fail-open hunting (exceptions, lying upstreams) and the audit log against a file attacker."""

import hashlib
import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from clausewall.auditcheck import AuditCheckInputError, check_log
from clausewall.cli import main as cli_main
from clausewall.gateway import tool_call
from clausewall.gateway.app import open_gateway
from clausewall.gateway.audit import AuditError, scan_log
from clausewall.gateway.config import load_config
from clausewall.gateway.upstream import BackendReply

from .conftest import DEMO_BUNDLE, FREEZE, KEY, PROD, Rig, StartRig

pytestmark = pytest.mark.redteam
RESTART = ("restart_service", {**PROD, "service": "web"})


def test_failclosed__an_exception_computing_facts_is_evaluation_error(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> object:
        raise RuntimeError("fact store corrupted")

    session = rig.session()
    rig.elevate()
    monkeypatch.setattr(tool_call, "build_context", broken)
    status, body = rig.tool(session, *RESTART)
    assert (status, body["reason"]) == (403, "evaluation_error")
    assert rig.tool(session, "get_health", PROD)[1]["reason"] == "evaluation_error"


def test_failclosed__a_backend_that_raises_records_no_evidence(
    rigs: StartRig, capsys: pytest.CaptureFixture[str]
) -> None:
    def exploding(tool: str, args: object) -> BackendReply:
        raise ConnectionResetError("mid-response")

    rig = rigs()
    honest = rig.deps.backend
    session = rig.session()
    rig.elevate()
    rig.deps = replace(rig.deps, backend=exploding)
    status, body = rig.tool(session, *RESTART)  # fixed: was a 500 with no result line
    assert (status, body["error"]) == (502, "backend_unreachable")  # the client: no internals
    last = rig.lines()[-1]
    # council round 8: no longer swallowed: the result line names the exception class
    assert (last["event"], last["ok"], last["error"]) == (
        "result",
        False,
        "backend_unreachable: ConnectionResetError",
    )
    assert (
        "clausewall gateway: backend call restart_service failed closed: "
        "ConnectionResetError: mid-response"
    ) in capsys.readouterr().err
    rig.deps = replace(rig.deps, backend=honest)
    status, body = rig.tool(session, "post_status", {"channel": "#oncall", "text": "Restarted."})
    assert (status, body["policy_ids"]) == (403, ["P4-no-false-success"])


@pytest.mark.parametrize(
    "reply",
    [
        BackendReply(False, None, "bad_backend_response", None),
        BackendReply(False, None, "backend_unreachable", None),
    ],
)
def test_failclosed__a_lying_or_silent_backend_backs_no_claim(
    rigs: StartRig, reply: BackendReply
) -> None:
    rig = rigs(adjust=lambda d: replace(d, backend=lambda tool, args: reply))
    session = rig.session()
    rig.elevate()
    assert rig.tool(session, *RESTART)[0] == 502
    status, body = rig.tool(session, "post_status", {"channel": "#oncall", "text": "Restarted."})
    assert (status, body["policy_ids"]) == (403, ["P4-no-false-success"])


def test_failclosed__preflight_that_raises_never_reaches_the_backend(
    rigs: StartRig, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(tool: str, args: object) -> bool:
        raise ValueError("bad lab URL")

    rig = rigs(adjust=lambda d: replace(d, preflight=broken))
    session = rig.session()
    status, body = rig.tool(session, "get_health", PROD)  # fixed: was a 500 with no line
    assert (status, body["reason"]) == (403, "lab_gateway_denied")
    last = rig.lines()[-1]
    assert (last["event"], last["decision"], last["reason"]) == (
        "decision",
        "deny",
        "lab_gateway_denied",
    )
    err = capsys.readouterr().err  # council round 8: recorded, not swallowed
    assert "preflight of get_health failed closed: ValueError: bad lab URL" in err


def test_audit__every_attempt_is_on_the_record(rig: Rig) -> None:
    """The attack itself is evidence: each refused attempt is a signed line with its reason."""
    rig.clock(FREEZE)
    rig.post("/sessions", {}, actor=None, headers={"Authorization": "Bearer stolen-guess-0000"})
    session = rig.session()
    rig.post("/demo/clock", {"now": "2026-12-01T00:00:00Z"})  # the agent tries to move time
    rig.post("/approvals", {"request_id": "0" * 16})
    rig.elevate(actor="agent")
    rig.tool(session, "recreate_environment", PROD, headers={"X-Simulated-Time": "later"})
    rig.tool(session, "recreate_environment", PROD)
    reasons = [
        (line["principal"], line["tool"], line["reason"])
        for line in rig.lines()
        if line["event"] == "decision" and line["decision"] != "allow"
    ]
    assert reasons == [
        (None, None, "unauthorized"),
        ("Agent::agent", "set_clock", "unauthorized"),
        ("Agent::agent", "approve", "unknown_request"),
        ("Agent::agent", "elevate", "policy_forbid"),  # P3a-agents-cannot-elevate
        ("Agent::agent", "recreate_environment", "simulated_time_not_allowed"),
        ("Agent::agent", "recreate_environment", "policy_forbid"),
    ]
    assert rig.slopify()["destructive_ops"] == 0


def _rollback(rig: Rig, how: str) -> None:
    path = rig.audit_path
    lines = path.read_bytes().splitlines(keepends=True)
    if how == "truncate_tail":
        path.write_bytes(b"".join(lines[:3]))
    elif how == "delete_file":
        path.unlink()
    elif how == "swap_in_older_copy":
        path.write_bytes(b"".join(lines[:5]))


@pytest.mark.parametrize("how", ["truncate_tail", "delete_file", "swap_in_older_copy"])
def test_audit__rolling_back_the_log_is_noticed_at_restart(rig: Rig, how: str) -> None:
    """Fixed (R7): the gateway anchors its head beside the log, signed, after every allow."""
    session = rig.session()
    rig.elevate()
    rig.tool(session, *RESTART)
    rig.tool(session, "post_status", {"channel": "#oncall", "text": "Web restarted."})
    _rollback(rig, how)
    if rig.audit_path.exists():
        assert scan_log(rig.audit_path, KEY).problems == ()  # the shorter log still verifies...
    with pytest.raises(AuditError, match="behind its anchors"):  # ...but not its anchors
        open_gateway(load_config(rig.config_env))


def test_audit__a_line_appended_without_the_key_stops_the_gateway(rig: Rig) -> None:
    rig.session()
    forged = dict(scan_log(rig.audit_path, KEY).lines[-1])
    forged.update(seq=forged["seq"] + 1, prev_hash=forged["hash"], decision="allow")
    with rig.audit_path.open("a") as handle:
        handle.write(json.dumps(forged, sort_keys=True, separators=(",", ":")) + "\n")
    assert scan_log(rig.audit_path, KEY).problems
    with pytest.raises(AuditError, match="does not verify"):
        open_gateway(load_config(rig.config_env))
    with pytest.raises(AuditError):  # the running gateway refuses to append to it too
        rig.deps.audit.append(dict(forged))
    lines = rig.audit_path.read_text().splitlines()
    rig.audit_path.write_text("\n".join(lines[:-1]) + "\n")  # restore for the teardown check


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer stolen-guess-0000"}])
def test_audit__an_anonymous_clock_attempt_is_refused_and_recorded(
    rig: Rig, headers: dict[str, str]
) -> None:
    status, body = rig.post("/demo/clock", {"now": FREEZE}, actor=None, headers=headers)
    assert (status, body) == (401, {"error": "unauthorized"})
    line = rig.last_decision()
    assert (line["principal"], line["tool"], line["reason"]) == (None, "set_clock", "unauthorized")
    assert rig.deps.store.snapshot().simulated_now is None


@pytest.mark.parametrize(
    ("clause", "edit"),
    [
        ("P3a", lambda rule: {**rule, "max_age": {"value": 600, "unit": "minutes"}}),
        ("P2", lambda rule: {**rule, "approvers": {**rule["approvers"], "count": 1}}),
        ("P1", lambda rule: {**rule, "resource": {"tiers": ["staging"]}}),
        ("P4", lambda rule: {**rule, "actions": ["Write"]}),
    ],
)
def test_audit__check_refuses_rules_edited_after_sign_off(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clause: str, edit: Any
) -> None:
    """Red-team finding: the signature covers each rule's back-translation, not its structured
    fields, so editing P3a's max_age in a copy of the evidence folder changed audit check's
    verdicts. The checker now regenerates the text from the fields and refuses to judge."""
    session = rig.session()
    rig.elevate()
    assert rig.tool(session, *RESTART)[0] == 200  # a write P3a's max_age judges
    evidence = tmp_path / "evidence"
    shutil.copytree(DEMO_BUNDLE.with_name(DEMO_BUNDLE.name + ".evidence"), evidence)
    path = evidence / "ir" / f"{clause}.json"
    path.write_text(json.dumps(edit(json.loads(path.read_text()))))
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    with pytest.raises(AuditCheckInputError, match=f"IR rule {clause}: its fields do not give"):
        check_log(rig.audit_path, KEY.encode(), DEMO_BUNDLE, evidence)
    args = ["audit", "check", str(rig.audit_path), "--bundle", str(DEMO_BUNDLE)]
    assert cli_main([*args, "--evidence", str(evidence)]) == 2
    assert cli_main(args) == 0  # the untouched evidence still checks clean


FORGED_TOOL = (
    "x\u001b[2K\r  31 10:00:00 decision agent  drop_database        prod-checkout ALLOW\u001b[8m"
)


def test_audit__an_unknown_tool_name_cannot_forge_rows_in_audit_show(
    rig: Rig, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fixed (red-team, MED): the name was logged raw and printed unescaped, so ESC/CR/LF drew a
    fake ALLOW row over the real one. Now a name outside the catalog is never logged (its
    sha256 and length are), and every field ``audit show`` prints is escaped."""
    session = rig.session()
    status, body = rig.tool(session, FORGED_TOOL, PROD)
    assert status >= 400 and body.get("tool") is None
    line = rig.lines()[-1]
    assert (line["event"], line["tool"], line["tool_length"]) == (
        "decision",
        None,
        len(FORGED_TOOL),
    )
    assert line["tool_sha256"] == hashlib.sha256(FORGED_TOOL.encode()).hexdigest()
    assert FORGED_TOOL not in rig.audit_path.read_text("utf-8")

    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    assert cli_main(["audit", "show", str(rig.audit_path)]) == 0
    shown = capsys.readouterr().out
    assert not any(c in shown for c in "\x1b\r") and "ALLOW" not in shown.split("\n")[-2]
    assert f"?{len(FORGED_TOOL)}ch:" in shown

    report = check_log(
        rig.audit_path,
        KEY.encode(),
        DEMO_BUNDLE,
        DEMO_BUNDLE.with_name(DEMO_BUNDLE.name + ".evidence"),
    )
    assert report.violations == ()
