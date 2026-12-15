"""Outbound HTTP: the Slopify backend call (section 2.1) and the optional lab preflight (section 1).

One bounded exchange (``signed_link.exchange``): no proxies from the environment, no redirects
followed, a limit on the size and on the whole time. The gateway sends its own re-serialisation of
the parsed ``{tool, args}``, never the agent's raw bytes, so the backend sees exactly what Cedar
evaluated.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from clausewall.canonical import CanonicalJsonError, sha256_json
from clausewall.signed_link import AnswerTooLargeError, LinkError, exchange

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
    """POST ``body`` as JSON; return (status, parsed JSON or None if the body is not JSON or too
    large). ``timeout`` bounds the whole answer, not each read of it."""
    try:
        status, raw = exchange(
            "POST", url, json.dumps(body).encode(), timeout, headers, MAX_RESPONSE_BYTES
        )
    except AnswerTooLargeError:
        return 0, None
    except LinkError as exc:
        raise UpstreamError(str(exc)) from exc
    try:
        return status, json.loads(raw)
    except (ValueError, RecursionError):
        return status, None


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
