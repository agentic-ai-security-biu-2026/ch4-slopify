"""``python -m agent.site.tty COMMAND...``: make stdin the controlling terminal, then run COMMAND.

The demo script waits for Enter on ``/dev/tty``, which exists only for a process with a
controlling terminal. The caller starts this in a new session with a pty as stdin."""

import fcntl
import os
import sys
import termios

if __name__ == "__main__":
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    os.execv(sys.argv[1], sys.argv[1:])
