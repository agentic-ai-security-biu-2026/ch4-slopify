"""How many POSTs one caller may make per minute, and how a refusal is recorded.

Callers are counted apart: each principal (whatever token it used), the demo-clock operator, and
everyone without a valid token together. So an agent that floods, with its token or without it,
spends only its own allowance, never an engineer's.

A flood must not fill the audit log either. Of the POSTs refused in one window, the first writes a
decision line (reason ``rate_limited``) at once; the others are only counted, and when the window
is over one more line says how many: ``rate_limited (41 more refused)``. ``app`` writes both; the
server asks for the second about twice a second and when it closes. A crash loses the count of the
window it happened in, not the first line.

Time is the machine's monotonic clock: the simulated time of demo mode cannot stretch a window.
"""

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

WINDOW_SECONDS = 60
DEFAULT_POSTS_PER_MINUTE = 600
RATE_LIMITED = "rate_limited"

Caller = str | None  # "Agent::agent", "Operator::demo-clock"; None: no valid token


def more_refused(count: int) -> str:
    """The reason on the line that stands for ``count`` refusals with no line of their own."""
    return f"{RATE_LIMITED} ({count} more refused)"


@dataclass(frozen=True)
class Refusal:
    retry_after: int  # whole seconds until the caller's window ends, at least 1
    first: bool  # the first of its window: it gets a line of its own


@dataclass(frozen=True)
class _Window:
    started: float
    posts: int = 0


class RateLimiter:
    """Fixed windows of ``WINDOW_SECONDS``, one per caller. Thread-safe, and bounded in memory:
    callers are the configured principals, the operator and ``None``."""

    def __init__(
        self,
        per_minute: int = DEFAULT_POSTS_PER_MINUTE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if per_minute < 1:
            raise ValueError("per_minute must be at least 1")
        self._limit, self._clock = per_minute, clock
        self._lock = threading.Lock()
        self._windows: dict[Caller, _Window] = {}
        self._uncounted: dict[Caller, int] = {}  # refusals of ended windows, not yet on record

    def check(self, caller: Caller) -> Refusal | None:
        """Count one POST by ``caller``; None when it is within the limit."""
        with self._lock:
            now = self._clock()
            self._end_windows(now)
            window = self._windows.get(caller, _Window(now))
            posts = window.posts + 1
            self._windows[caller] = _Window(window.started, posts)
            if posts <= self._limit:
                return None
            left = math.ceil(window.started + WINDOW_SECONDS - now)
            return Refusal(max(left, 1), first=posts == self._limit + 1)

    def take_refusals(self, everything: bool = False) -> tuple[tuple[Caller, int], ...]:
        """(caller, refusals with no line of their own) of every window that is over, or of all
        windows with ``everything`` (at shutdown). Each is handed out once."""
        with self._lock:
            self._end_windows(math.inf if everything else self._clock())
            taken = tuple(self._uncounted.items())
            self._uncounted = {}
            return taken

    def _end_windows(self, now: float) -> None:
        for caller, window in tuple(self._windows.items()):
            if now < window.started + WINDOW_SECONDS:
                continue
            del self._windows[caller]
            silent = window.posts - self._limit - 1
            if silent > 0:
                self._uncounted[caller] = self._uncounted.get(caller, 0) + silent
