"""Run the checker: ``python -m clausewall.checker``. Configuration from the environment:

- ``CLAUSEWALL_CHECKER_KEY_FILE``: its Ed25519 private key (PEM)
- ``CLAUSEWALL_CHECKER_RULES``: its safety checks (default ``policies/safety_checks.yaml``)
- ``CLAUSEWALL_CHECKER_PROBE_URL``: each environment's own probe, with ``{environment}`` where its
  id goes; never the backend's tool API
- ``CLAUSEWALL_CHECKER_HOST`` (default 127.0.0.1), ``CLAUSEWALL_CHECKER_PORT`` (default 8500)"""

import os
import signal
import sys
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

from clausewall.signed_link import SetupError, encode_key, port_number, required
from clausewall.signing import SigningError, load_private_key, public_bytes

from .protocol import is_lab_key
from .rules import RulesError, load_rules
from .service import ENVIRONMENT_SLOT, Checker, http_probe, make_server

REFUSED = 2
DEFAULT_RULES = "policies/safety_checks.yaml"


def probe_url(env: Mapping[str, str]) -> str:
    name = "CLAUSEWALL_CHECKER_PROBE_URL"
    url = required(env, name)
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or ENVIRONMENT_SLOT not in url:
        raise SetupError(f"{name} must be an http(s) URL containing {ENVIRONMENT_SLOT}")
    return url


def _serve(env: Mapping[str, str]) -> None:
    key = load_private_key(Path(required(env, "CLAUSEWALL_CHECKER_KEY_FILE")))
    rules = load_rules(Path(env.get("CLAUSEWALL_CHECKER_RULES") or DEFAULT_RULES))
    host = env.get("CLAUSEWALL_CHECKER_HOST") or "127.0.0.1"
    port = port_number(env, "CLAUSEWALL_CHECKER_PORT", "8500")
    server = make_server(host, port, Checker(key, rules, http_probe(probe_url(env))))
    public = public_bytes(key)
    print(
        f"Clausewall checker on http://{host}:{port}, public key {encode_key(public)}, "
        f"{len(rules.checks)} safety checks (sha256 {rules.sha256[:12]})",
        flush=True,
    )
    if is_lab_key(public):
        print(
            "!!! LAB KEY: its private half is published; never use it outside the lab", flush=True
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main() -> int:
    try:
        _serve(os.environ)
    except (SetupError, SigningError, RulesError) as exc:
        print(f"clausewall checker refused to start: {exc}", file=sys.stderr)
        return REFUSED
    return 0


def _stop(*_: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _stop)  # `docker stop` and `kill` end as Ctrl-C does
    sys.exit(main())
