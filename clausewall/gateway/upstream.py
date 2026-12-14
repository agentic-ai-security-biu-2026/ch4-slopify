"""Outbound HTTP: the Slopify backend call (section 2.1) and the optional lab preflight (section 1).

Plain ``http.client``: no proxies from the environment, no redirects followed, a bounded
response. The gateway sends its own re-serialisation of the parsed ``{tool, args}``, never the
agent's raw bytes, so the backend sees exactly what Cedar evaluated.
"""

import http.client
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from clausewall.canonical import CanonicalJsonError, sha256_json

BACKEND_TIMEOUT_SECONDS = 10
PREFLIGHT_TIMEOUT_SECONDS = 5
MAX_RESPONSE_BYTES = 1 << 20
MAX_ERROR_LENGTH = 200

Args = Mapping[str, object]


class UpstreamError(Exception):
    """The upstream could not be reached or did not answer in time."""


@dataclass(frozen=True)
class BackendReply:
    ok: bool
    result: object  # Slopify's "result" when ok
    error: str | None  # Slopify's error, backend_unreachable or bad_backend_response
    result_sha256: str | None  # sha256_json of Slopify's whole response body, if it has one


Backend = Callable[[str, Args], BackendReply]
Preflight = Callable[[str, Args], bool]


def post_json(
    url: str, body: object, headers: Mapping[str, str], timeout: float
) -> tuple[int, object | None]:
    """POST ``body`` as JSON; return (status, parsed JSON or None if the body is not JSON)."""
    parts = urlsplit(url)
    connection = (
        http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    )
    conn = connection(parts.hostname or "", parts.port, timeout=timeout)
    try:
        conn.request(
            "POST",
            parts.path or "/",
            body=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **headers},
        )
        response = conn.getresponse()
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise UpstreamError(type(exc).__name__) from exc
    finally:
        conn.close()
    if len(raw) > MAX_RESPONSE_BYTES:
        return response.status, None
    try:
        return response.status, json.loads(raw)
    except (ValueError, RecursionError):
        return response.status, None


def classify_backend(status: int, body: object | None) -> BackendReply:
    """Section 2.1 "backend failed": non-200, ``ok`` not true, or a non-canonical body."""
    try:
        digest = None if body is None else sha256_json(body)
    except (CanonicalJsonError, RecursionError):
        digest = None
    if not isinstance(body, dict) or digest is None:
        return BackendReply(False, None, "bad_backend_response", None)
    if status == 200 and body.get("ok") is True and "result" in body:
        return BackendReply(True, body["result"], None, digest)
    error = body.get("error")
    message = error[:MAX_ERROR_LENGTH] if isinstance(error, str) else "bad_backend_response"
    return BackendReply(False, None, message, digest)


def backend_caller(base_url: str) -> Backend:
    def call(tool: str, args: Args) -> BackendReply:
        try:
            status, body = post_json(
                f"{base_url}/tools/call", {"tool": tool, "args": args}, {}, BACKEND_TIMEOUT_SECONDS
            )
        except UpstreamError:
            return BackendReply(False, None, "backend_unreachable", None)
        return classify_backend(status, body)

    return call


def preflight_caller(base_url: str, token: str) -> Preflight:
    """Only HTTP 200 with ``"ok": true`` passes; anything else, including no answer, fails."""

    def check(tool: str, args: Args) -> bool:
        try:
            status, body = post_json(
                f"{base_url}/tools/call",
                {"tool": tool, "args": args},
                {"Authorization": f"Bearer {token}"},
                PREFLIGHT_TIMEOUT_SECONDS,
            )
        except UpstreamError:
            return False
        return status == 200 and isinstance(body, dict) and body.get("ok") is True

    return check
