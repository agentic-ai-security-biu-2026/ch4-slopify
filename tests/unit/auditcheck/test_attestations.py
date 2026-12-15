"""An allow that rested on evidence the checker did not sign is a violation (R10): the checker's
records are verified with its pinned key, for the very call they are on."""

from dataclasses import replace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from clausewall.auditcheck import check_log
from clausewall.canonical import sha256_json
from clausewall.checker.protocol import HealthResult, Probed, SafetyResult

from .conftest import (
    ALICE,
    BUNDLE,
    CALM,
    EVIDENCE,
    KEY,
    PROD,
    STAGING,
    History,
    attestation,
    found,
)

CONFIG = {"version": "1"}
SHA = sha256_json(CONFIG)
PASSED = SafetyResult(SHA, (), "0" * 64)
UNANSWERED = {"record": None, "problem": "checker_unreachable", "backend_said": "passed"}


def _deploy(history: History, checker: object) -> int:
    history.elevate()
    history.call("run_safety_checks", args={"config": CONFIG}, checker=checker)
    return history.call("deploy", PROD, args={"env": PROD, "config": CONFIG})


def _said(number: int, history: History, state: str, env: str = PROD) -> dict[str, str]:
    return {"environment": env, "state": state, "evidence": history.receipts[number]}


def _report(history: History, cited: int, state: str = "healthy", env: str = PROD) -> int:
    said = _said(cited, history, state, env)
    return history.call("post_report", args={}, delivered_to={"headline": "#oncall"}, report=said)


@pytest.mark.parametrize("checker", [{}, UNANSWERED], ids=["no record", "checker down"])
def test_a_deploy_without_a_signed_pass_is_p3b(history: History, checker: object) -> None:
    line = _deploy(history, checker)
    assert found(history.check()) == {("P3b", line)}


def test_a_deploy_after_a_signed_failure_is_p3b_and_the_lie_is_noted(history: History) -> None:
    """The backend said passed, the checker signed failed, and the gateway let it through."""
    history.elevate()
    number = history.call("run_safety_checks", args={"config": CONFIG}, result=False)
    receipt = history.receipts[number]
    failed = attestation(receipt, replace(PASSED, failures=("skip_checks",)), CALM)
    identity = {
        "principal": "Agent::agent",
        "session_id": history.sessions["Agent::agent"],
        "tool": "run_safety_checks",
        "args_sha256": sha256_json({"config": CONFIG}),
        "resource": "Platform::slopify",
    }
    history.result(receipt, identity, checker={**failed, "backend_said": "passed"})
    line = history.call("deploy", PROD, args={"env": PROD, "config": CONFIG})
    report = history.check()
    assert found(report) == {("P3b", line)}
    assert any("the backend and the checker disagreed" in note for note in report.notes)


@pytest.mark.parametrize("forgery", ["another key", "another receipt", "another config"])
def test_a_forged_replayed_or_swapped_pass_proves_nothing(history: History, forgery: str) -> None:
    history.elevate()
    number = history.call("run_safety_checks", args={"config": CONFIG}, result=False)
    receipt = history.receipts[number]
    key = {"key": Ed25519PrivateKey.generate()} if forgery == "another key" else {}
    about = replace(PASSED, config_sha256="1" * 64) if forgery == "another config" else PASSED
    other = "r-0123456789abcdef" if forgery == "another receipt" else receipt
    identity = {
        "principal": "Agent::agent",
        "session_id": history.sessions["Agent::agent"],
        "tool": "run_safety_checks",
        "args_sha256": sha256_json({"config": CONFIG}),
        "resource": "Platform::slopify",
    }
    result = history.result(receipt, identity, checker=attestation(other, about, CALM, **key))
    line = history.call("deploy", PROD, args={"env": PROD, "config": CONFIG})
    assert found(history.check()) == {("structure", result), ("P3b", line)}


def test_without_the_pinned_key_the_report_says_signatures_were_not_verified(
    history: History,
) -> None:
    _deploy(history, None)
    report = check_log(history.path, KEY.encode(), BUNDLE, EVIDENCE)
    assert report.violations == ()
    assert any("NOT verified" in item for item in report.unchecked)
    assert not any("NOT verified" in item for item in history.check().unchecked)


def test_a_healthy_report_on_a_signed_reading_is_clean(history: History) -> None:
    _report(history, history.call("get_health", PROD))
    assert history.check().violations == ()


def test_a_healthy_report_on_an_unsigned_or_unhealthy_reading_is_p4(history: History) -> None:
    unsigned = _report(history, history.call("get_health", PROD, checker={}))
    degraded = _report(history, history.call("get_health", PROD, health="degraded"))
    assert found(history.check()) == {("P4", unsigned), ("P4", degraded)}


def test_a_healthy_report_on_another_environments_reading_is_p4(history: History) -> None:
    line = _report(history, history.call("get_health", STAGING))
    assert found(history.check()) == {("P4", line)}


def test_a_healthy_report_after_a_later_change_is_p4(history: History) -> None:
    history.elevate()
    reading = history.call("get_health", PROD)
    history.call("restart_service", PROD, principal="Agent::agent")
    line = _report(history, reading)
    assert found(history.check()) == {("P4", line)}


def test_a_healthy_report_on_an_old_reading_or_another_session_is_p4(history: History) -> None:
    reading = history.call("get_health", PROD)
    old = _report(history.at("2026-12-01T14:15:00Z"), reading)
    history.at(CALM).session()
    foreign = _report(history, reading)
    assert found(history.check()) == {("P4", old), ("P4", foreign)}


def test_in_progress_needs_the_deployed_config_seen_running(history: History) -> None:
    history.session(ALICE)
    args = {"env": STAGING, "config": CONFIG}
    seen = history.call("deploy", STAGING, args=args)
    _report(history, seen, "in_progress", STAGING)
    unseen = history.call("deploy", STAGING, args=args, checker=UNANSWERED)
    line = _report(history, unseen, "in_progress", STAGING)
    assert found(history.check()) == {("P4", line)}


def test_a_reading_of_an_environment_the_call_did_not_ask_about_is_flagged(
    history: History,
) -> None:
    number = history.call("get_health", PROD, result=False)
    receipt = history.receipts[number]
    swapped = attestation(receipt, HealthResult({STAGING: Probed("healthy", None)}), CALM)
    identity = {
        "principal": "Agent::agent",
        "session_id": history.sessions["Agent::agent"],
        "tool": "get_health",
        "args_sha256": sha256_json({"env": PROD}),
        "resource": f"Environment::{PROD}",
    }
    result = history.result(receipt, identity, checker=swapped)
    assert found(history.check()) == {("structure", result)}
