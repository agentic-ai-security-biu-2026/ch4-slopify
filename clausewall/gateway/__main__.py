"""Run the gateway: ``python -m clausewall.gateway [--init-audit]`` (configuration:
docs/CONTRACTS.md §13).

The gateway refuses to start on a missing or empty audit log with no anchors (residual R7):
deleting both files needs no key, and would otherwise restart it on a fresh history in silence.
``--init-audit`` (or ``CLAUSEWALL_AUDIT_INIT=1``) declares a first start, and the gateway says
loudly on stderr that it began a new log. A configured witness that already knows the log
overrules that declaration. A second gateway on the same log is refused (``<log>.lock``)."""

import argparse
import os
import signal
import sys
from collections.abc import Sequence

from clausewall.checker.protocol import is_lab_key as checker_lab_key
from clausewall.filelock import LockedError, hold
from clausewall.gateway.app import open_gateway
from clausewall.gateway.audit import INIT_ENV, AuditError, AuditLog, first_start
from clausewall.gateway.config import Config, ConfigError, load_config
from clausewall.gateway.pipeline import Deps
from clausewall.gateway.server import make_server
from clausewall.signing import public_bytes
from clausewall.witness.protocol import is_lab_key

REFUSED = 2
NO_WITNESS = (
    "!!! NO AUDIT WITNESS (CLAUSEWALL_WITNESS_URL is not set): whoever controls this host can roll "
    "the audit log back together with its anchors, and nothing will notice (residual R7). !!!"
)


NO_CHECKER = (
    "!!! NO CHECKER (CLAUSEWALL_CHECKER_URL is not set): the backend's own word is never believed, "
    "so no config counts as checked and no environment as healthy. Rule P3b denies every config "
    "change to production, and healthy reports are refused (residual R10). !!!"
)
LAB_CHECKER = (
    "!!! LAB KEY for the checker: its private half is published, so anyone can forge its answers. "
    "Never use it outside the lab. !!!"
)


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


def _witness_banner(config: Config) -> str | None:
    witness = config.witness
    if witness is None:
        return NO_WITNESS
    if is_lab_key(witness.public_key) or is_lab_key(public_bytes(witness.signing_key)):
        return (
            "!!! LAB KEYS for the audit witness: their private halves are published, so anyone can "
            "forge its receipts. Never use them outside the lab. !!!"
        )
    return None


def _checker_banner(config: Config) -> str | None:
    if config.checker is None:
        return NO_CHECKER
    return LAB_CHECKER if checker_lab_key(config.checker.public_key) else None


def _open(config: Config, init: bool) -> tuple[Deps, bool]:
    fresh = first_start(config.audit_path, config.anchor_path, init=init)
    return open_gateway(config), fresh


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    init = args.init_audit or os.environ.get(INIT_ENV, "") == "1"
    try:
        config = load_config(os.environ)
        with hold(config.audit_path):
            deps, fresh = _open(config, init)
            return _serve(config, deps, fresh)
    except (ConfigError, AuditError, LockedError) as exc:
        print(f"clausewall gateway refused to start: {exc}", file=sys.stderr)
        return REFUSED


def _serve(config: Config, deps: Deps, fresh: bool) -> int:
    first = _init_banner(config, deps) if fresh else None
    for banner in (first, _witness_banner(config), _checker_banner(config)):
        if banner:
            print(banner, file=sys.stderr, flush=True)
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


def _stop(*_: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _stop)  # `docker stop` and `kill` end as Ctrl-C does
    sys.exit(main())
