"""One process per file: an exclusive lock held for as long as the process runs.

The lock is on ``<file>.lock`` beside the file, taken without waiting. The operating system drops
it when the process ends, however it ends, so a leftover lock file never blocks a start."""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SUFFIX = ".lock"


class LockedError(RuntimeError):
    """Another process holds the lock, or the lock file cannot be used."""


@contextmanager
def hold(path: Path) -> Iterator[None]:
    """Hold the lock of ``path`` inside the ``with`` block; raises LockedError if it is taken."""
    target = path.resolve()
    lock = target.with_name(target.name + SUFFIX)
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise LockedError(f"cannot open the lock file {lock}: {exc}") from exc
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LockedError(
                f"another process is already writing {path} (it holds {lock}); "
                "two writers would fork the log. Stop it first"
            ) from exc
        yield
    finally:
        os.close(handle)
