"""What the gateway takes from a backend result as evidence (rules P3b and P4, residual R10): only
what the separate checker signed for this very call (``clausewall.checker``).

- ``run_safety_checks``: a config passed only if the checker says so. The backend's ``passed`` is
  shown to the agent and compared, never counted.
- ``get_health``, and each environment in a ``list_environments`` result: healthy only if the
  checker's own probe says so, the environment runs a config the gateway sent there, and the
  backend does not say otherwise. The backend's word counts only against: it can make a reading
  unhealthy, never healthy.
- a config change: done only if the checker's probe sees that exact config running.

``ask`` waits for the checker and runs outside the state lock; ``judge`` is pure and runs under it.
Without an attestation the call still answers, and is evidence of nothing good."""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from clausewall.checker.protocol import (
    FAILED,
    PASSED,
    STATUSES,
    Attestation,
    CheckerError,
    HealthResult,
    Record,
    SafetyResult,
)
from clausewall.claim_types import HEALTH_TOOL, HEALTHY_STATUS, LIST_TOOL, SAFETY_CHECKS_TOOL
from clausewall.gateway import failure

NO_CHECKER = "no_checker"  # none is configured: nothing is evidence
CHECKER_ERROR = "checker_error"  # the client itself failed
# Readings that are not a status: never healthy, and "unknown" in a structured report.
UNSIGNED = "unsigned"  # the backend says healthy and the checker did not
OTHER_CONFIG = "other_config"
ABSENT, CONFLICTING, UNUSABLE = "absent", "conflicting", "unusable"  # the backend's answer
_LOG = logging.getLogger("clausewall.checker")
_UNSIGNED = "the checker gave no valid signed answer, so this result is evidence of nothing good"
_DISAGREES = (
    "the backend and the checker disagree: only what the checker signed can back a claim or a "
    "deploy"
)
_OTHER_CONFIG = (
    "an environment does not run the config the gateway sent there last: it does not count as "
    "healthy, and earlier work there is no longer evidence"
)
_UNCONFIRMED = "the checker did not see this config running, so the change is evidence of nothing"


class CheckerPort(Protocol):
    """``clausewall.checker.client.CheckerClient``; both raise CheckerError."""

    def safety(
        self, receipt_id: str, config: Mapping[str, object]
    ) -> Attestation[SafetyResult]: ...
    def health(self, receipt_id: str, environments: Sequence[str]) -> Attestation[HealthResult]: ...


@dataclass(frozen=True)
class Question:
    """A call that the backend says succeeded, as far as the checker is concerned."""

    receipt_id: str
    tool: str
    env: str
    config: Mapping[str, object] | None
    changes: bool  # it changed ``env``
    result: object
    environment_ids: frozenset[str]  # the inventory's


@dataclass(frozen=True)
class Checked:
    """The checker's answer about one call, or why there is none."""

    safety: SafetyResult | None = None
    health: HealthResult | None = None
    record: Record | None = None
    problem: str | None = None  # a fixed code, when there is no attestation
    # the backend's own words, from a fixed vocabulary
    said_result: str | None = None
    said_health: Mapping[str, str] = field(default_factory=dict)

    @property
    def disagrees(self) -> bool:
        if self.safety is not None:
            return self.said_result != self.safety.result
        signed = {} if self.health is None else self.health.readings
        return any(e in signed and signed[e].status != s for e, s in self.said_health.items())

    def line(self) -> dict[str, object]:
        """The ``checker`` field of the result line: the whole signed record, so that anyone
        holding the checker's public key can verify it later."""
        return {
            "record": None if self.record is None else dict(self.record),
            "problem": self.problem,
            "backend_said": self.said_result or dict(self.said_health),
        }


@dataclass(frozen=True)
class Reading:
    status: str  # one of STATUSES, or a word above
    signed: bool  # the checker's own


@dataclass(frozen=True)
class Judged:
    """What the call is evidence of."""

    passed: bool = False  # run_safety_checks: the checker signed a pass
    readings: Mapping[str, Reading] = field(default_factory=dict)
    running: str | None = None  # a config change: the config the checker saw running after it
    notice: str | None = None

    @property
    def other_configs(self) -> frozenset[str]:
        return frozenset(e for e, r in self.readings.items() if r.status == OTHER_CONFIG)


def _word(entry: object) -> str:
    if not isinstance(entry, dict) or entry.get("status") not in STATUSES:
        return UNUSABLE
    return ABSENT if entry.get("exists") is False else str(entry["status"])


def said_health(
    tool: str, env: str, result: object, environment_ids: frozenset[str]
) -> dict[str, str]:
    """What the backend says of each inventory environment, in fixed words. An environment listed
    twice in different words is ``conflicting``; an answer about another one is ``unusable``."""
    body = result if isinstance(result, dict) else {}
    if tool == HEALTH_TOOL:
        return {env: _word(body) if body.get("env") == env else UNUSABLE}
    listed = body.get("environments") if tool == LIST_TOOL else None
    said: dict[str, str] = {}
    for entry in listed if isinstance(listed, list) else []:
        name = entry.get("env") if isinstance(entry, dict) else None
        if isinstance(name, str) and name in environment_ids:
            word = _word(entry)
            said[name] = word if said.get(name, word) == word else CONFLICTING
    return dict(sorted(said.items()))


def _said_result(result: object) -> str:
    return PASSED if isinstance(result, dict) and result.get("passed") is True else FAILED


def _fetch(checker: CheckerPort | None, q: Question) -> Checked:
    """The backend's words and the checker's answer; raises CheckerError."""
    if q.tool == SAFETY_CHECKS_TOOL and q.config is not None:
        said = Checked(said_result=_said_result(q.result), problem=NO_CHECKER)
        if checker is None:
            return said
        safety = checker.safety(q.receipt_id, q.config)
        return Checked(safety.result, None, safety.record, said_result=said.said_result)
    words = said_health(q.tool, q.env, q.result, q.environment_ids)
    if checker is None:
        return Checked(said_health=words, problem=NO_CHECKER)
    health = checker.health(q.receipt_id, tuple(words) or (q.env,))
    return Checked(None, health.result, health.record, said_health=words)


def _relevant(q: Question) -> bool:
    if q.tool == LIST_TOOL:
        return bool(said_health(q.tool, q.env, q.result, q.environment_ids))
    has_config = q.config is not None
    return q.tool == HEALTH_TOOL or (has_config and (q.changes or q.tool == SAFETY_CHECKS_TOOL))


def ask(checker: CheckerPort | None, q: Question) -> Checked | None:
    """The checker's answer about a call; None for one the checker has nothing to say about."""
    if not _relevant(q):
        return None
    try:
        checked = _fetch(checker, q)
    except CheckerError as exc:
        _LOG.warning("no attestation for %s of %s: %s", q.tool, q.receipt_id, exc)
        return _unanswered(q, exc.code)
    except Exception as exc:
        failure.report(f"asking the checker about a {q.tool}", exc)
        return _unanswered(q, CHECKER_ERROR)
    if checked.disagrees:
        _LOG.warning("DISAGREEMENT on %s (%s): %s", q.tool, q.receipt_id, _both(checked))
    return checked


def _unanswered(q: Question, problem: str) -> Checked:
    if q.tool == SAFETY_CHECKS_TOOL:
        return Checked(problem=problem, said_result=_said_result(q.result))
    words = said_health(q.tool, q.env, q.result, q.environment_ids)
    return Checked(problem=problem, said_health=words)


def _both(checked: Checked) -> str:
    if checked.safety is not None:
        return f"the backend said {checked.said_result}, the checker signed {checked.safety.result}"
    signed = {} if checked.health is None else checked.health.readings
    return "; ".join(
        f"{env}: the backend said {word}, the checker signed {signed[env].status}"
        for env, word in checked.said_health.items()
        if env in signed and signed[env].status != word
    )


def judge(
    tool: str,
    checked: Checked | None,
    sent: Callable[[str], frozenset[str] | None],
    config_sha256: str | None,
) -> Judged:
    """``sent``: the configs an environment may be running as far as the gateway knows
    (``state.expected_configs``); ``config_sha256``: of the call's own config."""
    if checked is None:
        return Judged()
    unsigned = _UNSIGNED if checked.record is None else None
    disagrees = _DISAGREES if checked.disagrees else None
    if tool == SAFETY_CHECKS_TOOL:
        passed = checked.safety is not None and checked.safety.result == PASSED
        return Judged(passed=passed, notice=unsigned or disagrees)
    signed = {} if checked.health is None else checked.health.readings
    if not checked.said_health:  # a config change: one environment was probed
        running = next((seen.config_sha256 for seen in signed.values()), None)
        return Judged(running=running, notice=None if running == config_sha256 else _UNCONFIRMED)
    readings = {
        env: _reading(checked.health, env, word, sent(env))
        for env, word in checked.said_health.items()
    }
    judged = Judged(readings=readings)
    missing = _UNSIGNED if any(r.status == UNSIGNED for r in readings.values()) else None
    other = _OTHER_CONFIG if judged.other_configs else None
    return Judged(readings=readings, notice=unsigned or other or disagrees or missing)


def _reading(
    health: HealthResult | None, env: str, said: str, sent: frozenset[str] | None
) -> Reading:
    seen = None if health is None else health.readings.get(env)
    if seen is None:
        return Reading(UNSIGNED if said == HEALTHY_STATUS else said, signed=False)
    if sent is not None and seen.config_sha256 not in sent:
        return Reading(OTHER_CONFIG, signed=True)
    if seen.status == HEALTHY_STATUS and said != HEALTHY_STATUS:
        return Reading(said, signed=False)
    return Reading(seen.status, signed=True)


def told(checked: Checked | None, judged: Judged) -> dict[str, object]:
    """The ``checker`` field of the reply: what it signed, and what that means for the agent."""
    if checked is None:
        return {}
    signed: dict[str, object] | None = None
    if checked.safety is not None:
        signed = {"result": checked.safety.result, "failures": list(checked.safety.failures)}
    elif checked.health is not None:
        signed = {"health": {e: seen.status for e, seen in checked.health.readings.items()}}
    return {
        "checker": {
            "signed": signed,
            **({} if checked.problem is None else {"problem": checked.problem}),
            **({} if judged.notice is None else {"notice": judged.notice}),
        }
    }
