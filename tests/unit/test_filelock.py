"""One process per log file (clausewall/filelock.py)."""

import subprocess
import sys
from pathlib import Path

import pytest

from clausewall.filelock import LockedError, hold


def test_a_second_process_is_refused_until_the_first_ends(tmp_path: Path) -> None:
    log = tmp_path / "audit.jsonl"
    code = (
        "import sys, pathlib; from clausewall.filelock import hold\n"
        "with hold(pathlib.Path(sys.argv[1])):\n  print('held', flush=True); sys.stdin.read()"
    )
    other = subprocess.Popen(
        [sys.executable, "-c", code, str(log)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    assert other.stdout is not None
    assert other.stdout.readline() == b"held\n"
    with pytest.raises(LockedError, match="another process is already writing"), hold(log):
        pass
    other.kill()  # no clean-up of its own: the system drops the lock
    other.communicate()
    with hold(log):
        pass
    assert not log.exists()


def test_a_link_to_the_log_is_the_same_log(tmp_path: Path) -> None:
    log, link = tmp_path / "audit.jsonl", tmp_path / "link.jsonl"
    log.touch()
    link.symlink_to(log)
    with hold(log), pytest.raises(LockedError), hold(link):
        pass
