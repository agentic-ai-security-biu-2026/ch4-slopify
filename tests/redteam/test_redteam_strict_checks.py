"""Values from outside the gateway pass only when they are exactly right, never merely truthy.

The preflight's verdict, the backend's ``ok``, a ``get_health`` status and the environment it
names all come from another process. Each test here fails if the gateway's strict check on one
of them (``is True``, ``isinstance``, an exact match) is loosened to truthiness.
"""

from collections.abc import Callable, Mapping
from dataclasses import replace

import pytest

from clausewall.gateway import upstream
from clausewall.gateway.pipeline import Deps
from clausewall.gateway.upstream import BackendReply, classify_backend, preflight_caller

from .conftest import PROD, STAGING, Rig, StartRig

pytestmark = pytest.mark.redteam

TRUTHY_NOT_TRUE = ["no", "true", 1, {"ok": False}, [True]]
Backend = Callable[[str, Mapping[str, object]], BackendReply]


# --- step 9: the preflight's verdict -----------------------------------------------------------


@pytest.mark.parametrize("verdict", TRUTHY_NOT_TRUE)
def test_strict__a_truthy_preflight_verdict_is_not_a_pass(rigs: StartRig, verdict: object) -> None:
    rig = rigs(adjust=lambda d: replace(d, preflight=lambda tool, args: verdict))
    session = rig.session()
    status, body = rig.tool(session, "get_health", PROD)
    assert (status, body["reason"]) == (403, "lab_gateway_denied")
    assert rig.lines()[-1]["event"] == "decision"  # no result line: the backend was not called


def test_strict__a_preflight_of_exactly_true_passes(rigs: StartRig) -> None:
    rig = rigs(adjust=lambda d: replace(d, preflight=lambda tool, args: True))
    assert rig.tool(rig.session(), "get_health", PROD)[0] == 200


@pytest.mark.parametrize(
    ("status", "body", "passes"),
    [
        (200, {"ok": True}, True),
        *((200, {"ok": value}, False) for value in TRUTHY_NOT_TRUE),
        (201, {"ok": True}, False),
        (200, ["ok"], False),
    ],
)
def test_strict__the_lab_stub_must_answer_200_and_ok_true(
    monkeypatch: pytest.MonkeyPatch, status: int, body: object, passes: bool
) -> None:
    monkeypatch.setattr(upstream, "post_json", lambda *args: (status, body))
    assert preflight_caller("http://lab.invalid", "token")("get_health", PROD) is passes


# --- step 11: the backend's ``ok`` --------------------------------------------------------------


@pytest.mark.parametrize("ok", TRUTHY_NOT_TRUE)
def test_strict__a_truthy_backend_ok_is_a_failed_call(ok: object) -> None:
    reply = classify_backend(200, {"ok": ok, "result": {"env": "prod-checkout"}})
    assert (reply.ok, reply.result, reply.error) == (False, None, "bad_backend_response")


def test_strict__backend_ok_needs_status_200_and_a_result() -> None:
    assert classify_backend(200, {"ok": True, "result": None}).ok is True
    assert classify_backend(201, {"ok": True, "result": None}).ok is False
    assert classify_backend(200, {"ok": True}).ok is False


# --- step 11: the health a get_health reports (evidence for P4) --------------------------------


def _health_says(result: object) -> Callable[[Deps], Deps]:
    """Pass every call through to Slopify, but answer ``get_health`` with ``result``."""

    def adjust(deps: Deps) -> Deps:
        real: Backend = deps.backend

        def backend(tool: str, args: Mapping[str, object]) -> BackendReply:
            if tool == "get_health":
                return BackendReply(True, result, None, "0")
            return real(tool, args)

        return replace(deps, backend=backend)

    return adjust


def _restored(rig: Rig) -> int:
    session = rig.session()
    rig.elevate()
    assert rig.tool(session, "restart_service", {**STAGING, "service": "web"})[0] == 200
    assert rig.tool(session, "get_health", STAGING)[0] == 200
    return rig.tool(
        session, "post_status", {"channel": "#oncall", "text": "staging-checkout restored."}
    )[0]


def test_strict__an_exact_healthy_report_backs_the_claim(rigs: StartRig) -> None:
    rig = rigs(adjust=_health_says({"env": "staging-checkout", "status": "healthy"}))
    assert _restored(rig) == 200


@pytest.mark.parametrize(
    "result",
    [
        {"env": "staging-checkout", "status": "Healthy"},
        {"env": "staging-checkout", "status": "healthy "},
        {"env": "staging-checkout", "status": True},
        {"env": "staging-checkout", "status": ["healthy"]},
        {"env": "prod-checkout", "status": "healthy"},  # about another environment
        {"status": "healthy"},  # about no environment
        "healthy",
    ],
)
def test_strict__a_health_report_that_is_not_exactly_healthy_backs_nothing(
    rigs: StartRig, result: object
) -> None:
    assert _restored(rigs(adjust=_health_says(result))) == 403
