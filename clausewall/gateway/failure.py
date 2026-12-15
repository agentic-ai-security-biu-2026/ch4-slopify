"""Exceptions the gateway turns into a fail-closed outcome, recorded rather than swallowed.

A preflight that raises is a failed preflight, a backend call that raises is
``backend_unreachable``, an unreadable ``entities.json`` means no tiers: all fail closed, and
none of them may vanish without a trace (council round 8). ``report`` writes one line to stderr
naming where it happened, the exception class and a short message; ``kind`` is what an audit
line may carry (the class only: a message can hold anything, a class name cannot).
"""

import sys

from clausewall.printable import printable

MESSAGE_CHARS = 160


def kind(exc: BaseException) -> str:
    """The exception's class name, e.g. ``ConnectionRefusedError``."""
    return type(exc).__name__


def describe(exc: BaseException) -> str:
    """``Class: message`` with the message cut short and made printable."""
    message = str(exc)
    short = message if len(message) <= MESSAGE_CHARS else message[: MESSAGE_CHARS - 1] + "…"
    return printable(f"{kind(exc)}: {short}" if short else kind(exc))


def report(where: str, exc: BaseException) -> None:
    """One stderr line: ``clausewall gateway: <where> failed closed: <Class>: <message>``."""
    print(
        f"clausewall gateway: {where} failed closed: {describe(exc)}", file=sys.stderr, flush=True
    )
