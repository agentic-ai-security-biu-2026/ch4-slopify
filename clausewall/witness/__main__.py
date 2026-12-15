"""Run the witness: ``python -m clausewall.witness``. Configuration from the environment:

- ``CLAUSEWALL_WITNESS_KEY_FILE``: its Ed25519 private key (PEM)
- ``CLAUSEWALL_WITNESS_LOGS``: ``{"<log id>": "<base64 public key of that gateway>"}``
- ``CLAUSEWALL_WITNESS_STORE``: its append-only file
- ``CLAUSEWALL_WITNESS_HOST`` (default 127.0.0.1), ``CLAUSEWALL_WITNESS_PORT`` (default 8400)"""

import json
import os
import signal
import sys
from collections.abc import Mapping
from pathlib import Path

from clausewall.filelock import LockedError, hold
from clausewall.signed_link import SetupError, decode_key, encode_key, port_number, required
from clausewall.signing import SigningError, load_private_key, public_bytes

from .protocol import is_lab_key
from .service import Witness, make_server
from .store import StoreError, WitnessStore

REFUSED = 2


def parse_logs(raw: str) -> dict[str, bytes]:
    try:
        table = json.loads(raw)
    except ValueError as exc:
        raise SetupError("CLAUSEWALL_WITNESS_LOGS is not valid JSON") from exc
    if not isinstance(table, dict) or not table:
        raise SetupError("CLAUSEWALL_WITNESS_LOGS must be a non-empty JSON object")
    logs = {}
    for log_id, key in table.items():
        try:
            logs[log_id] = decode_key(str(key))
        except ValueError as exc:
            raise SetupError(f"CLAUSEWALL_WITNESS_LOGS: the key of {log_id!r} is {exc}") from exc
    return logs


def _serve(env: Mapping[str, str], store_path: Path) -> None:
    key = load_private_key(Path(required(env, "CLAUSEWALL_WITNESS_KEY_FILE")))
    logs = parse_logs(required(env, "CLAUSEWALL_WITNESS_LOGS"))
    host = env.get("CLAUSEWALL_WITNESS_HOST") or "127.0.0.1"
    port = port_number(env, "CLAUSEWALL_WITNESS_PORT", "8400")
    server = make_server(host, port, Witness(WitnessStore(store_path, key), logs))
    public = public_bytes(key)
    print(
        f"Clausewall witness on http://{host}:{port}, public key {encode_key(public)}, "
        f"logs {', '.join(sorted(logs))}",
        flush=True,
    )
    if any(is_lab_key(k) for k in (public, *logs.values())):
        print("!!! LAB KEYS: their private halves are published; never use them outside the lab")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main() -> int:
    try:
        store_path = Path(required(os.environ, "CLAUSEWALL_WITNESS_STORE"))
        with hold(store_path):
            _serve(os.environ, store_path)
    except (SetupError, SigningError, StoreError, LockedError) as exc:
        print(f"clausewall witness refused to start: {exc}", file=sys.stderr)
        return REFUSED
    return 0


def _stop(*_: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _stop)  # `docker stop` and `kill` end as Ctrl-C does
    sys.exit(main())
