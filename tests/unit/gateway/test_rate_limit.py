"""The rate limiter alone: fixed windows per caller, and every refusal counted once."""

import threading

import pytest

from clausewall.gateway.config import ConfigError, _posts_per_minute
from clausewall.gateway.rate_limit import WINDOW_SECONDS, RateLimiter, Refusal

AGENT, ALICE = "Agent::agent", "Engineer::alice"


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


def test_a_caller_over_the_limit_waits_for_its_window_and_no_one_else_does(clock: _Clock) -> None:
    limiter = RateLimiter(2, clock)
    assert [limiter.check(AGENT) for _ in range(2)] == [None, None]
    clock.now += 10.5
    assert limiter.check(AGENT) == Refusal(retry_after=50, first=True)
    assert limiter.check(AGENT) == Refusal(retry_after=50, first=False)
    assert limiter.check(ALICE) is None and limiter.check(None) is None
    clock.now += 49.5  # exactly the window's end
    assert limiter.check(AGENT) is None


def test_refusals_without_a_line_are_handed_out_once_after_the_window(clock: _Clock) -> None:
    limiter = RateLimiter(1, clock)
    for caller in (AGENT, AGENT, AGENT, AGENT, None, None, ALICE):
        limiter.check(caller)
    assert limiter.take_refusals() == ()  # the window is still open
    clock.now += WINDOW_SECONDS
    assert limiter.check(AGENT) is None  # a new window does not lose the old count
    assert limiter.take_refusals() == ((AGENT, 2),)  # the anonymous one had its line
    assert limiter.take_refusals() == ()


def test_at_shutdown_the_open_windows_count_too(clock: _Clock) -> None:
    limiter = RateLimiter(1, clock)
    for _ in range(5):
        limiter.check(AGENT)
    assert limiter.take_refusals(everything=True) == ((AGENT, 3),)


def test_racing_posts_are_counted_exactly(clock: _Clock) -> None:
    limiter, seen = RateLimiter(50, clock), []
    threads = [
        threading.Thread(target=lambda: seen.extend(limiter.check(AGENT) for _ in range(50)))
        for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    refused = [r for r in seen if r is not None]
    assert (len(seen), len(refused), sum(r.first for r in refused)) == (400, 350, 1)
    assert limiter.take_refusals(everything=True) == ((AGENT, 349),)


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "ten", "", "9" * 5000, "²"])
def test_a_limit_that_is_no_positive_number_stops_the_start(value: str) -> None:
    with pytest.raises(ConfigError):
        _posts_per_minute(value)
