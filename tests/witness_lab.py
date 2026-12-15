"""A real witness on a spare 127.0.0.1 port, for the tests of the gateway and the commands."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from pathlib import Path

from clausewall.signed_link import encode_key
from clausewall.signing import load_private_key, public_bytes
from clausewall.witness.client import WitnessSettings
from clausewall.witness.protocol import DEFAULT_LOG_ID
from clausewall.witness.service import Witness, make_server
from clausewall.witness.store import WitnessStore

ROOT = Path(__file__).resolve().parents[1]
GATEWAY_PEM = ROOT / "lab" / "witness" / "gateway.ed25519.lab-only-not-secret.pem"
WITNESS_PEM = ROOT / "lab" / "witness" / "witness.ed25519.lab-only-not-secret.pem"
GATEWAY_KEY = load_private_key(GATEWAY_PEM)
WITNESS_KEY = load_private_key(WITNESS_PEM)
WITNESS_PUBLIC = public_bytes(WITNESS_KEY)


@dataclass(frozen=True)
class RunningWitness:
    url: str
    store: WitnessStore
    store_path: Path
    server: ThreadingHTTPServer

    @property
    def env(self) -> dict[str, str]:
        """The gateway's variables for this witness."""
        return {
            "CLAUSEWALL_WITNESS_URL": self.url,
            "CLAUSEWALL_WITNESS_PUBKEY": encode_key(WITNESS_PUBLIC),
            "CLAUSEWALL_GATEWAY_KEY_FILE": str(GATEWAY_PEM),
        }

    @property
    def settings(self) -> WitnessSettings:
        return WitnessSettings(self.url, WITNESS_PUBLIC, DEFAULT_LOG_ID, GATEWAY_KEY)

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@contextmanager
def running_witness(store_path: Path, port: int = 0) -> Iterator[RunningWitness]:
    store = WitnessStore(store_path, WITNESS_KEY)
    logs = {DEFAULT_LOG_ID: public_bytes(GATEWAY_KEY)}
    server = make_server("127.0.0.1", port, Witness(store, logs))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    running = RunningWitness(
        f"http://127.0.0.1:{server.server_address[1]}", store, store_path, server
    )
    try:
        yield running
    finally:
        running.stop()
