"""Gateway configuration from the environment (docs/CONTRACTS.md section 13), read once.

``load_config`` raises ``ConfigError`` for anything the gateway must refuse to start with: no
usable token map, no receipt key, no bundle directory, a malformed URL or port, a bad demo clock
token. A missing bundle *pin* is not an error here: the gateway starts and denies everything
(section 8).
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from clausewall.catalog import NAMESPACE, EntityUid
from clausewall.checker.client import CheckerSettings
from clausewall.gateway.rate_limit import DEFAULT_POSTS_PER_MINUTE
from clausewall.signed_link import decode_key
from clausewall.signing import SigningError, load_private_key
from clausewall.witness.client import WitnessSettings
from clausewall.witness.protocol import DEFAULT_LOG_ID

MIN_TOKEN_LENGTH = 16
_TOKEN = re.compile(r"[\x21-\x7e]+")  # printable ASCII, no spaces: it travels in a header
_PRINCIPAL = re.compile(r"(Agent|Engineer)::([A-Za-z0-9_-]+)")

TokenDigests = tuple[tuple[bytes, EntityUid], ...]


class ConfigError(ValueError):
    """The gateway must not start with this configuration."""


@dataclass(frozen=True)
class Config:
    tokens: TokenDigests  # sha256(token) -> principal; the tokens themselves are not kept
    bundle_dir: Path
    bundle_pin: str | None
    receipt_key: str
    audit_path: Path
    backend_url: str
    lab_gateway_url: str | None
    lab_gateway_token: str
    demo_clock_token: bytes | None  # sha256 of CLAUSEWALL_DEMO_CLOCK_TOKEN; None: real clock
    host: str
    port: int
    # the audit log's signed checkpoints (residual R7); None: ``<audit_path>.anchors``
    anchor_path: Path | None = None
    witness: WitnessSettings | None = None  # None: a rollback of log and anchors is not caught
    checker: CheckerSettings | None = None  # None: nothing is evidence for P3b or a healthy report
    posts_per_minute: int = DEFAULT_POSTS_PER_MINUTE  # per caller (``rate_limit``)


def token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def parse_tokens(raw: str | None) -> TokenDigests:
    """``{"<token>": "Agent::agent", ...}`` -> digests mapped to ``Slopify::Agent::"agent"``."""
    if not raw:
        raise ConfigError("CLAUSEWALL_TOKENS is not set")
    try:
        table = json.loads(raw)
    except ValueError as exc:
        raise ConfigError("CLAUSEWALL_TOKENS is not valid JSON") from exc
    if not isinstance(table, dict) or not table:
        raise ConfigError("CLAUSEWALL_TOKENS must be a non-empty JSON object")
    digests = []
    for token, principal in table.items():
        _check_token("CLAUSEWALL_TOKENS: every token", token)
        match = _PRINCIPAL.fullmatch(principal) if isinstance(principal, str) else None
        if match is None:
            raise ConfigError("CLAUSEWALL_TOKENS: values must be Agent::<id> or Engineer::<id>")
        uid = EntityUid(type=f"{NAMESPACE}::{match[1]}", id=match[2])
        digests.append((token_digest(token), uid))
    return tuple(digests)


def _check_token(name: str, token: str) -> None:
    if len(token) < MIN_TOKEN_LENGTH or not _TOKEN.fullmatch(token):
        raise ConfigError(
            f"{name} must be >= {MIN_TOKEN_LENGTH} printable ASCII characters without spaces"
        )


def demo_clock_token(raw: str | None, tokens: TokenDigests) -> bytes | None:
    """The operator's token for ``POST /demo/clock`` (section 4), kept as its sha256; unset means
    no demo clock. It must not be any principal's token: the agent never holds it."""
    if not raw:
        return None
    _check_token("CLAUSEWALL_DEMO_CLOCK_TOKEN", raw)
    digest = token_digest(raw)
    if any(digest == known for known, _ in tokens):
        raise ConfigError(
            "CLAUSEWALL_DEMO_CLOCK_TOKEN must differ from every CLAUSEWALL_TOKENS token"
        )
    return digest


def _url(name: str, value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"{name} must be an http(s) URL")
    return value.rstrip("/")


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "")
    if not value:
        raise ConfigError(f"{name} is not set")
    return value


def _port(value: str) -> int:
    if not value.isascii() or not value.isdigit() or not 0 <= int(value) <= 65535:
        raise ConfigError("CLAUSEWALL_PORT must be a port number")
    return int(value)


def _posts_per_minute(value: str) -> int:
    if not value.isascii() or not value.isdigit() or not 1 <= len(value) <= 9 or int(value) < 1:
        raise ConfigError("CLAUSEWALL_POSTS_PER_MINUTE must be a whole number of at least 1")
    return int(value)


def witness_settings(env: Mapping[str, str]) -> WitnessSettings | None:
    """The audit witness (residual R7), or None when no variable names one. Half a configuration
    is refused, so a typo cannot switch the witness off in silence."""
    names = ("CLAUSEWALL_WITNESS_URL", "CLAUSEWALL_WITNESS_PUBKEY", "CLAUSEWALL_GATEWAY_KEY_FILE")
    if not any(env.get(name) for name in names):
        return None
    url, public, key_file = (_required(env, name) for name in names)
    base = _url(names[0], url)
    try:
        pinned = decode_key(public)
    except ValueError as exc:
        raise ConfigError(f"{names[1]} is {exc}") from exc
    try:
        own = load_private_key(Path(key_file))
    except SigningError as exc:
        raise ConfigError(f"{names[2]}: {exc}") from exc
    return WitnessSettings(
        url=base,
        public_key=pinned,
        log_id=env.get("CLAUSEWALL_WITNESS_LOG_ID") or DEFAULT_LOG_ID,
        signing_key=own,
    )


def checker_settings(env: Mapping[str, str]) -> CheckerSettings | None:
    """The checker of what the backend reports (residual R10), or None when no variable names
    one: then nothing counts as checked or healthy. Half a configuration is refused."""
    names = ("CLAUSEWALL_CHECKER_URL", "CLAUSEWALL_CHECKER_PUBKEY")
    if not any(env.get(name) for name in names):
        return None
    url, public = (_required(env, name) for name in names)
    try:
        key = decode_key(public)
    except ValueError as exc:
        raise ConfigError(f"{names[1]} is {exc}") from exc
    return CheckerSettings(_url(names[0], url), key)


def load_config(env: Mapping[str, str]) -> Config:
    lab_url = env.get("CLAUSEWALL_LAB_GATEWAY_URL") or None
    tokens = parse_tokens(env.get("CLAUSEWALL_TOKENS"))
    return Config(
        tokens=tokens,
        bundle_dir=Path(_required(env, "CLAUSEWALL_BUNDLE")),
        bundle_pin=env.get("CLAUSEWALL_BUNDLE_SHA256") or None,
        receipt_key=_required(env, "CLAUSEWALL_RECEIPT_KEY"),
        audit_path=Path(env.get("CLAUSEWALL_AUDIT_PATH") or "audit/audit.jsonl"),
        backend_url=_url(
            "CLAUSEWALL_BACKEND_URL", env.get("CLAUSEWALL_BACKEND_URL") or "http://127.0.0.1:8200"
        ),
        lab_gateway_url=None if lab_url is None else _url("CLAUSEWALL_LAB_GATEWAY_URL", lab_url),
        lab_gateway_token=env.get("GATEWAY_TOKEN") or "lab-gateway-token",
        demo_clock_token=demo_clock_token(env.get("CLAUSEWALL_DEMO_CLOCK_TOKEN"), tokens),
        host=env.get("CLAUSEWALL_HOST") or "127.0.0.1",
        port=_port(env.get("CLAUSEWALL_PORT") or "8100"),
        anchor_path=Path(p) if (p := env.get("CLAUSEWALL_AUDIT_ANCHOR_PATH")) else None,
        witness=witness_settings(env),
        checker=checker_settings(env),
        posts_per_minute=_posts_per_minute(
            env.get("CLAUSEWALL_POSTS_PER_MINUTE") or str(DEFAULT_POSTS_PER_MINUTE)
        ),
    )
