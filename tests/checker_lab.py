"""The lab checker in-process, for tests that open a gateway: the real service function and the
real client, with Slopify's own probe behind it and no sockets."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from clausewall.checker.client import CheckerClient
from clausewall.checker.protocol import LAB_PUBLIC_KEY, Probed
from clausewall.checker.rules import load_rules
from clausewall.checker.service import Checker, Probe, ProbeError, attest
from clausewall.signed_link import decode_key
from clausewall.signing import load_private_key
from slopify.probe import reading
from slopify.server import Store

ROOT = Path(__file__).resolve().parents[1]
CHECKER_PEM = ROOT / "lab" / "checker" / "checker.ed25519.lab-only-not-secret.pem"
CHECKER_KEY = load_private_key(CHECKER_PEM)
CHECKER_PUBLIC = decode_key(LAB_PUBLIC_KEY)
RULES = load_rules(ROOT / "policies" / "safety_checks.yaml")
Clock = Callable[[], datetime]


def store_probe(store: Store) -> Probe:
    def probe(environment: str) -> Probed:
        found = reading(store, environment)
        if found is None:
            raise ProbeError("not an answer about this environment")
        config = found["config_sha256"]
        return Probed(str(found["status"]), None if config is None else str(config))

    return probe


def lab_checker(store: Store, clock: Clock) -> Checker:
    return Checker(CHECKER_KEY, RULES, store_probe(store), clock)


def lab_client(store: Store, clock: Clock) -> CheckerClient:
    checker = lab_checker(store, clock)
    return CheckerClient(CHECKER_PUBLIC, lambda raw: attest(checker, raw), clock)
