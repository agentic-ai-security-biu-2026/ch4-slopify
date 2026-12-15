"""Run the gateway: ``python -m clausewall.gateway [--init-audit]`` (configuration:
docs/CONTRACTS.md §13).

The gateway refuses to start on a missing or empty audit log with no anchors (residual R7):
deleting both files needs no key, and would otherwise restart it on a fresh history in silence.
``--init-audit`` (or ``CLAUSEWALL_AUDIT_INIT=1``) declares a first start, and the gateway says
loudly on stderr that it began a new log."""

import argparse
import os
import sys
from collections.abc import Sequence

from clausewall.gateway.app import open_gateway
from clausewall.gateway.audit import INIT_ENV, AuditError, AuditLog, first_start
from clausewall.gateway.config import Config, ConfigError, load_config
from clausewall.gateway.pipeline import Deps
from clausewall.gateway.server import make_server

REFUSED = 2


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m clausewall.gateway",
        description="The Clausewall gateway (configuration from CLAUSEWALL_* variables).",
    )
    parser.add_argument(
        "--init-audit",
        action="store_true",
        help="declare a first start: allow a missing or empty audit log with no anchors and "
        f"begin a new history (same as {INIT_ENV}=1). Without it such a start is refused.",
    )
    return parser.parse_args(argv)


def _init_banner(config: Config, deps: Deps) -> str:
    anchor = deps.audit.anchor_path if isinstance(deps.audit, AuditLog) else None
    return (
        "!!! AUDIT INIT: started a NEW audit history at "
        f"{config.audit_path} (genesis anchor in {anchor}), because a first start was declared "
        f"(--init-audit / {INIT_ENV}=1). Anything that was at this path before is not in it. "
        "If this was not a deliberate first start, stop the gateway and investigate. !!!"
    )


def _open(config: Config, init: bool) -> tuple[Deps, bool]:
    fresh = first_start(config.audit_path, config.anchor_path, init=init)
    return open_gateway(config), fresh


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    init = args.init_audit or os.environ.get(INIT_ENV, "") == "1"
    try:
        config = load_config(os.environ)
        deps, fresh = _open(config, init)
    except (ConfigError, AuditError) as exc:
        print(f"clausewall gateway refused to start: {exc}", file=sys.stderr)
        return REFUSED
    if fresh:
        print(_init_banner(config, deps), file=sys.stderr, flush=True)
    server = make_server(config.host, config.port, deps)
    bundle = "ok" if deps.bundle is not None else "INVALID (every request is denied)"
    print(f"Clausewall gateway on http://{config.host}:{config.port}, bundle {bundle}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        try:
            if isinstance(deps.audit, AuditLog):
                deps.audit.checkpoint()
        except AuditError as exc:
            print(f"final audit anchor failed: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
