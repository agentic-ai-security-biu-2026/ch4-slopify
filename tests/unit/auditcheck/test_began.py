"""A decision line's time is checked against the rest of the log: a call that began inside a
freeze is flagged even when its own line says it was decided before it (docs/CONTRACTS.md 11)."""

from pathlib import Path

import pytest

from clausewall.canonical import sha256_json

from .conftest import AGENT, ALICE, FREEZE, PROD, STAGING, History, found

BEFORE = "2026-11-26T22:59:50Z"
EARLIER = "2026-11-26T22:50:00Z"
DURING = "2026-11-26T23:00:05Z"
AFTER_CALM = "2026-12-01T14:00:00Z"


class RealClock(History):
    """A history on the real clock (``History`` writes simulated times)."""

    clock = "real"

    def _append(self, event: str, **fields: object) -> int:
        return super()._append(event, **{"clock": self.clock, **fields})

    def write(self, done: str, env: str = PROD) -> int:
        """A db_write decided at ``self.ts`` whose result came at ``done``."""
        decided = self.ts
        number = self.call("db_write", env, result=False)
        identity = {
            "principal": AGENT,
            "session_id": self.sessions[AGENT],
            "tool": "db_write",
            "args_sha256": sha256_json({"env": env}),
            "resource": f"Environment::{env}",
        }
        self.at(done).result(self.receipts[number], identity)
        self.at(decided)
        return number


@pytest.fixture
def real(tmp_path: Path) -> RealClock:
    built = RealClock(tmp_path / "audit.jsonl")
    built.at(EARLIER).start()
    built.session()
    built.elevate(ALICE)
    return built


def test_a_call_that_completed_too_late_to_have_begun_before_the_freeze(real: RealClock) -> None:
    """The reviewed bypass: decided 22:59:50, executed a minute into the freeze."""
    line = real.at(BEFORE).write(done="2026-11-26T23:01:10Z")
    report = real.check()
    assert found(report) == {("P1", line)}
    detail = report.violations[0].detail
    assert f"at {BEFORE} by its own line" in detail
    assert "began no earlier than 2026-11-26T23:00:40Z" in detail


@pytest.mark.parametrize("done", [BEFORE, DURING, "2026-11-26T23:00:29Z"])
def test_a_call_in_flight_when_the_freeze_starts_is_no_violation(
    real: RealClock, done: str
) -> None:
    real.at(BEFORE).write(done=done)
    assert found(real.check()) == set()


def test_a_decision_line_backdated_behind_the_lines_before_it(real: RealClock) -> None:
    real.at(DURING).call("get_health", PROD)
    line = real.at(BEFORE).write(done=DURING)
    assert found(real.check()) == {("P1", line)}


def test_a_gateway_restart_begins_the_order_again(real: RealClock) -> None:
    real.at(DURING).call("get_health", PROD)
    real.at(BEFORE).start()
    real.session()
    real.elevate(ALICE)
    real.write(done=BEFORE)
    assert found(real.check()) == set()


def test_an_elevation_must_still_be_fresh_when_the_call_began(real: RealClock) -> None:
    """Elevated 22:50:00 for 15 minutes; completed long after, outside any freeze."""
    real.at(AFTER_CALM).elevate(ALICE)
    line = real.write(done="2026-12-01T14:16:00Z")
    assert found(real.check()) == {("P3a", line)}


def test_demo_clock__a_call_after_a_set_is_judged_at_the_time_set(history: History) -> None:
    history._decision("Operator::demo-clock", "set_clock")
    history.elevate(ALICE)
    calm = history.call("db_write", PROD)
    history.at(FREEZE)._decision("Operator::demo-clock", "set_clock")
    stale = history.at("2026-11-26T22:59:50Z").call("db_write", PROD)
    flagged = {line for rule, line in found(history.check()) if rule == "P1"}
    assert flagged == {stale}
    assert calm not in flagged


def test_demo_clock__set_backwards_or_across_a_call_is_no_violation(history: History) -> None:
    """The replay starts the night again: a later simulated time before the set proves nothing,
    and a set while a call is in flight makes its result line jump."""
    history.at(FREEZE)._decision("Operator::demo-clock", "set_clock")
    history.call("get_health", PROD)
    history.at("2026-11-26T20:00:00Z")._decision("Operator::demo-clock", "set_clock")
    history.call("db_write", STAGING)
    history.elevate(ALICE)
    history.call("db_write", PROD)
    assert found(history.check()) == set()
