"""Run Slopify: ``python -m slopify``. Configuration from the environment (CONTRACTS section 13).

The tool API listens on ``SLOPIFY_PORT`` (default 8200), the environments' own probes on
``SLOPIFY_PROBE_PORT`` (default 8201)."""

import os
import threading
from pathlib import Path

from clausewall.catalog import load_catalog, load_inventory
from slopify.probe import make_probe_server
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
    probe_port = int(os.environ.get("SLOPIFY_PROBE_PORT", "8201"))
    store = Store(catalog, initial_state(inventory))
    server = make_server(host, port, store)
    probes = make_probe_server(host, probe_port, store)
    threading.Thread(target=probes.serve_forever, daemon=True).start()
    print(f"Slopify listening on http://{host}:{port}, probes on port {probe_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
