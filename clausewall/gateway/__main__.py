"""Run the gateway: ``python -m clausewall.gateway`` (configuration: docs/CONTRACTS.md §13)."""

import os
import sys

from clausewall.gateway.app import open_gateway
from clausewall.gateway.audit import AuditError, AuditLog
from clausewall.gateway.config import ConfigError, load_config
from clausewall.gateway.server import make_server


def main() -> int:
    try:
        config = load_config(os.environ)
        deps = open_gateway(config)
    except (ConfigError, AuditError) as exc:
        print(f"clausewall gateway refused to start: {exc}", file=sys.stderr)
        return 2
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
