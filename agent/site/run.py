"""One run of the demo script in a pseudo-terminal: start it, press Enter for it, stop it.

The script is the same one ``make demo-view`` runs, with the same pauses. Only its printed lines
are read: the pause it waits at, the act it is in and the address of its live view."""

import codecs
import contextlib
import fcntl
import os
import pty
import re
import signal
import struct
import subprocess
import sys
import termios
import threading
from dataclasses import dataclass, field
from pathlib import Path

SCRIPT = Path("demo/run-the-night.sh")
ACTS = range(1, 7)
COLUMNS, ROWS = 110, 40
MAX_TEXT = 1_000_000  # characters of output kept for the page
STOP_SECONDS = 4.0
PROMPT = re.compile(r"^  \[Enter (?:for|to) ([^\]]+)\] ?")
LAST_PROMPT = "stop the live view"
VIEW_URL = re.compile(r"^live view: (http://127\.0\.0\.1:\d+)\b")
ACT_LINE = re.compile(r"^==== (?:Act (\d)|(Scoreboard))")


class NotNowError(Exception):
    """The button does not fit where the demo is (pressed twice, or on an old page)."""


@dataclass
class _Run:
    number: int
    process: subprocess.Popen[bytes]
    terminal: int
    whole: bool  # all the acts, not one
    text: str = ""
    line: str = ""  # the line still being printed: a pause is a line without an end
    steps: int = 0  # how many times Enter was pressed
    act: str | None = None
    view_url: str | None = None
    ended: bool = False
    reader: threading.Thread | None = field(default=None, repr=False)

    @property
    def prompt(self) -> str | None:
        found = None if self.ended else PROMPT.match(self.line)
        return found[1] if found else None

    def read(self, chunk: str) -> None:
        *whole, self.line = (self.line + chunk).replace("\r", "").split("\n")
        for line in whole:
            if PROMPT.match(line):
                continue
            if view := VIEW_URL.match(line):
                self.view_url = view[1]
                continue
            if act := ACT_LINE.match(line):
                self.act = act[1] or "scoreboard"
            if len(self.text) < MAX_TEXT:
                self.text += line + "\n"


class Demo:
    """At most one run at a time. Thread-safe."""

    def __init__(self, script: Path = SCRIPT) -> None:
        self._script = script
        self._lock = threading.Lock()  # guards the run's fields
        self._switching = threading.Lock()  # one start or stop at a time
        self._run: _Run | None = None
        self._count = 0

    def start(self, act: int | None = None) -> None:
        """Run the whole demo, or one act. Ends a run that is still going."""
        if act is not None and act not in ACTS:
            raise ValueError("no such act")
        with self._switching:
            self._end()
            flags = ["--local", "--view", *([] if act is None else ["--act", str(act)])]
            terminal, inside = pty.openpty()
            try:
                fcntl.ioctl(inside, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))
                process = subprocess.Popen(
                    [sys.executable, "-m", "agent.site.tty", str(self._script.resolve()), *flags],
                    stdin=inside,
                    stdout=inside,
                    stderr=inside,
                    start_new_session=True,  # its own process group, so that stop ends all of it
                )
            except OSError:
                os.close(terminal)
                raise
            finally:
                os.close(inside)
            with self._lock:
                self._count += 1
                run = self._run = _Run(self._count, process, terminal, act is None)
            run.reader = threading.Thread(target=self._follow, args=(run,), daemon=True)
            run.reader.start()

    def _follow(self, run: _Run) -> None:
        decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        while True:
            try:
                data = os.read(run.terminal, 65536)
            except OSError:  # Linux: the last process in the terminal is gone
                data = b""
            with self._lock:
                if not data:
                    run.read("\n")
                    run.ended = True
                    return
                run.read(decode(data))

    def press_enter(self, number: int, steps: int) -> None:
        """Go on from the pause the page showed: run ``number`` after ``steps`` presses."""
        with self._lock:
            run = self._run
            if run is None or run.prompt is None or (run.number, run.steps) != (number, steps):
                raise NotNowError
            run.steps += 1
            run.line = ""
            os.write(run.terminal, b"\n")

    def stop(self) -> None:
        with self._switching:
            self._end()

    def _end(self) -> None:
        run = self._run
        if run is None or run.terminal < 0:
            return
        for sent in (signal.SIGTERM, signal.SIGKILL):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(run.process.pid, sent)
            with contextlib.suppress(subprocess.TimeoutExpired):
                run.process.wait(STOP_SECONDS)
        if run.reader is not None:
            run.reader.join(STOP_SECONDS)
        with self._lock:
            os.close(run.terminal)
            run.terminal, run.ended = -1, True

    def view(self) -> tuple[int, str | None]:
        """The run's number and the address of its live view, None when there is none."""
        with self._lock:
            run = self._run
            return self._count, None if run is None or run.ended else run.view_url

    def snapshot(self, number: int = 0, after: int = 0) -> dict[str, object]:
        """Where the demo is, and its output from character ``after`` (all of it if the page last
        saw another run)."""
        with self._lock:
            run = self._run
            if run is None:
                return {"run": 0, "status": "idle", "text": "", "size": 0}
            if run.ended:
                status = "ended"
            elif run.prompt == LAST_PROMPT:
                status = "done"
            else:
                status = "waiting" if run.prompt else "running"
            return {
                "run": run.number,
                "status": status,
                "steps": run.steps,
                "act": run.act,
                "whole": run.whole,
                "next": run.prompt,
                "text": run.text[after:] if number == run.number else run.text,
                "size": len(run.text),
            }
