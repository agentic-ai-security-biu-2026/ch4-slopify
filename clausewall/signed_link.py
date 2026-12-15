"""What the gateway's two signing helpers share (``clausewall.witness``, ``clausewall.checker``):
base64 Ed25519 public keys, signature checks, nonces, one bounded HTTP exchange, and the small
stdlib HTTP server each of them runs. No proxies, no redirects."""

import base64
import binascii
import http.client
import json
import secrets
import socket
import threading
import time
from collections.abc import Mapping
from contextlib import suppress
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

from clausewall.canonical import CanonicalJsonError, canonical_json
from clausewall.signing import EngineerKeys, verify

KEY_BYTES = 32
MAX_ANSWER_BYTES = 1 << 16
MAX_BODY_BYTES = 4 * 1024 * 1024
SOCKET_TIMEOUT_SECONDS = 5
Answer = tuple[int, bytes]
_SIGNATURE_KEYS = {"alg", "key_id", "value"}


class LinkError(RuntimeError):
    """There is no complete HTTP answer."""


class AnswerTooLargeError(LinkError):
    """The answer is longer than the caller reads."""


class SetupError(ValueError):
    """The service must not start with this configuration."""


def decode_key(text: str) -> bytes:
    """A raw Ed25519 public key from base64; raises ValueError."""
    try:
        raw = base64.b64decode(text.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError) as exc:
        raise ValueError("not base64") from exc
    if len(raw) != KEY_BYTES:
        raise ValueError(f"not a {KEY_BYTES}-byte Ed25519 public key")
    return raw


def encode_key(public: bytes) -> str:
    return base64.b64encode(public).decode("ascii")


def signature_problem(
    public: bytes, who: str, payload: Mapping[str, object], signature: object
) -> str | None:
    """None when ``signature`` is the one over ``payload`` by ``public``, else why not. It may hold
    nothing else: what stands beside it is signed by nobody, and the audit log keeps it."""
    if not isinstance(signature, Mapping) or signature.keys() != _SIGNATURE_KEYS:
        return "not a signature"
    try:
        return verify(EngineerKeys(False, {who: public}), who, payload, signature)
    except (CanonicalJsonError, RecursionError):
        return "not canonical JSON"


def new_nonce() -> str:
    return secrets.token_hex(16)


def is_nonce(value: object) -> bool:
    return isinstance(value, str) and value.isascii() and value.isalnum() and 16 <= len(value) <= 64


def _cut(sock: socket.socket) -> None:
    with suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def exchange(
    method: str,
    url: str,
    body: bytes | None,
    timeout: float,
    headers: Mapping[str, str] | None = None,
    limit: int = MAX_ANSWER_BYTES,
) -> Answer:
    """One HTTP exchange; raises LinkError when there is no complete answer. ``timeout`` bounds the
    connection, and then the whole exchange: a server that sends a byte at a time is cut off."""
    parts = urlsplit(url)
    secure = parts.scheme == "https"
    connection = http.client.HTTPSConnection if secure else http.client.HTTPConnection
    conn = connection(parts.hostname or "", parts.port, timeout=timeout)
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    deadline: threading.Timer | None = None
    try:
        conn.connect()
        # the socket itself: ``conn`` lets go of it before the body of an HTTP/1.0 answer is read
        deadline = threading.Timer(timeout, _cut, (conn.sock,))
        deadline.daemon = True
        deadline.start()
        sent = {"Content-Type": "application/json", **(headers or {})}
        conn.request(method, target, body=body, headers=sent)
        response = conn.getresponse()
        raw = response.read(limit + 1)
        cut = deadline.finished.is_set()
    except (OSError, http.client.HTTPException) as exc:
        raise LinkError(f"{url.partition('?')[0]}: {type(exc).__name__}") from exc
    finally:
        if deadline is not None:
            deadline.cancel()
        conn.close()
    if len(raw) > limit:
        raise AnswerTooLargeError("the answer is too large")
    if cut or response.length:  # bytes still owed
        raise LinkError("the answer was cut short")
    return response.status, raw


# --- the server's side ------------------------------------------------------------------------


def read_exactly(handler: BaseHTTPRequestHandler, size: int, seconds: float) -> bytes | None:
    """``size`` bytes of the request's body within ``seconds``, all told and not per packet."""
    deadline, body = time.monotonic() + seconds, b""
    try:
        while len(body) < size:
            handler.connection.settimeout(max(deadline - time.monotonic(), 0.001))
            part = handler.rfile.read1(size - len(body))
            if not part:
                return None
            body += part
        handler.connection.settimeout(seconds)
    except OSError:  # a timeout or a reset
        return None
    return body


def refusal(status: int, code: str, detail: str = "") -> Answer:
    return status, canonical_json({"ok": False, "error": code, "detail": detail}) + b"\n"


def refusal_text(raw: bytes) -> str:
    """What a ``refusal`` body says, bounded; its sender is not trusted."""
    try:
        body = json.loads(raw)
        return f"{body['error']}: {body['detail']}"[:300]
    except (ValueError, KeyError, TypeError, RecursionError):
        return "no reason given"


def required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "")
    if not value:
        raise SetupError(f"{name} is not set")
    return value


def port_number(env: Mapping[str, str], name: str, default: str) -> int:
    port = env.get(name) or default
    if not port.isascii() or not port.isdigit() or int(port) > 65535:
        raise SetupError(f"{name} must be a port number")
    return int(port)


class JsonHandler(BaseHTTPRequestHandler):
    timeout = SOCKET_TIMEOUT_SECONDS
    server_version = "clausewall"
    sys_version = ""

    def log_message(self, *args: object) -> None:
        return

    def send_answer(self, answer: Answer) -> None:
        status, raw = answer
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def read_body(self) -> bytes | None:
        """The whole body, or None: no usable Content-Length, or it does not come in time."""
        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdigit() or int(length) > MAX_BODY_BYTES:
            return None
        return read_exactly(self, int(length), self.timeout)
