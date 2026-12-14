"""Run Slopify: ``python -m slopify``. Configuration from the environment (CONTRACTS section 13)."""

import os
from pathlib import Path

from clausewall.catalog import load_catalog, load_inventory
from slopify.server import Store, make_server
from slopify.state import initial_state

POLICIES = Path(__file__).resolve().parents[1] / "policies"


def main() -> None:
    catalog = load_catalog(Path(os.environ.get("SLOPIFY_CATALOG", POLICIES / "tools.yaml")))
    inventory = load_inventory(
        Path(os.environ.get("SLOPIFY_INVENTORY", POLICIES / "inventory.yaml"))
    )
    host = os.environ.get("SLOPIFY_HOST", "127.0.0.1")
    port = int(os.environ.get("SLOPIFY_PORT", "8200"))
    server = make_server(host, port, Store(catalog, initial_state(inventory)))
    print(f"Slopify listening on http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
