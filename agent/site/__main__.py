"""The demo with buttons, at http://127.0.0.1:8310 (``make demo-site``)."""

import argparse
import signal
import sys
import webbrowser
from collections.abc import Sequence

from agent.site.run import SCRIPT, Demo
from agent.site.server import HOST, make_server

PORT = 8310


def _interrupt(*_: object) -> None:
    raise KeyboardInterrupt


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent.site", description=__doc__)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--open", action="store_true", help="open the page in the browser")
    opts = parser.parse_args(argv)
    if not SCRIPT.is_file():
        print(f"demo site: run it from the repository's root ({SCRIPT} not found)", file=sys.stderr)
        return 2
    demo = Demo()
    try:
        server = make_server(opts.port, demo)
    except OSError as exc:
        print(f"demo site: port {opts.port}: {exc.strerror}; try --port", file=sys.stderr)
        return 2
    for closing in (signal.SIGTERM, signal.SIGHUP):  # a closed terminal ends the demo too
        signal.signal(closing, _interrupt)
    url = f"http://{HOST}:{server.server_address[1]}"
    print(f"Clausewall demo site on {url} (Ctrl-C ends it)", flush=True)
    if opts.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        demo.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
