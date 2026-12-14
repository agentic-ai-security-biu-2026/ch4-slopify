"""Run the live view: ``python -m clausewall.liveview --audit PATH --slopify URL``.

Configured by the flags below only: no environment variables, no secrets.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from clausewall.liveview.auditfeed import AuditFeed
from clausewall.liveview.sentences import load_signed_sentences
from clausewall.liveview.server import Viewer, allowed_hosts, load_static, make_server
from clausewall.liveview.slopify_state import SlopifyState, StateUrlError

DEFAULT_RUNBOOK = Path("policies/slopify-runbook.md")
DEFAULT_BUNDLE = Path("build/demo-bundle")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m clausewall.liveview", description=__doc__)
    parser.add_argument("--audit", type=Path, required=True, help="the gateway's audit log (read)")
    parser.add_argument("--slopify", required=True, help="Slopify base URL; only /state is read")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8300)
    parser.add_argument(
        "--runbook", type=Path, default=DEFAULT_RUNBOOK, help="clause sentences (optional)"
    )
    parser.add_argument(
        "--bundle",
        type=Path,
        default=DEFAULT_BUNDLE,
        help="the compiled bundle; a runbook sentence is shown only if this bundle signed it",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    opts = _parser().parse_args(argv)
    try:
        state = SlopifyState(opts.slopify)
    except StateUrlError as exc:
        print(f"liveview refused to start: {exc}", file=sys.stderr)
        return 2
    viewer = Viewer(
        feed=AuditFeed(opts.audit, load_signed_sentences(opts.runbook, opts.bundle)),
        state=state,
        static=load_static(),
        allowed_hosts=allowed_hosts(opts.host),
    )
    server = make_server(opts.host, opts.port, viewer)
    shown = "127.0.0.1" if opts.host in ("0.0.0.0", "::") else opts.host
    print(f"Clausewall live view on http://{shown}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
