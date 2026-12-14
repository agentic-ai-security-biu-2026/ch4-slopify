"""Minimal client for the gateway HTTP API (docs/CONTRACTS.md section 2), standard library only,
plus ``clausewall.signing`` to sign approvals and elevations.

The same calls work against bare Slopify, which answers the gateway-only endpoints as no-ops.
"""

import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass

from clausewall.signing import lab_approval, lab_elevation

TIMEOUT_SECONDS = 15


class ClientError(Exception):
    """Transport failure or a response that is not a JSON object."""


@dataclass(frozen=True)
class Response:
    status: int
    body: Mapping[str, object]


def _parse(status: int, raw: bytes, url: str) -> Response:
    try:
        body = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise ClientError(f"{url}: HTTP {status} with a body that is not JSON") from exc
    if not isinstance(body, dict):
        raise ClientError(f"{url}: HTTP {status} with a JSON body that is not an object")
    return Response(status, body)


def request_json(
    url: str, *, body: object = None, headers: Mapping[str, str] | None = None
) -> Response:
    """GET (no body) or POST (JSON body) ``url``; any HTTP status is a Response."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={**(headers or {})})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            return _parse(resp.status, resp.read(), url)
    except urllib.error.HTTPError as err:
        return _parse(err.code, err.read(), url)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ClientError(f"cannot reach {url}: {reason}") from exc


class GatewayClient:
    """One method per gateway endpoint. No request carries a time: the gateway's clock decides.

    An approval is signed (``clausewall.signing``): the client signs the record the engineer last
    looked up with ``pending`` for that request, with the lab key of the engineer the gateway
    named, at the gateway time the lookup carried. Without a lookup or a lab key it sends no
    signature, and the gateway refuses the approval (``approval_unsigned``). An elevation is
    signed the same way, over the agent's current session as ``POST /pending {"agent"}`` names
    it; that lookup is part of ``elevate`` (not a separate step a caller records)."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self._lookups: dict[tuple[str, str], Mapping[str, object]] = {}

    def _post(self, path: str, body: object, token: str, session: str | None) -> Response:
        return self._send(path, body, token, session)

    def _send(self, path: str, body: object, token: str, session: str | None) -> Response:
        headers = {"Authorization": f"Bearer {token}"}
        if session is not None:
            headers["X-Session-Id"] = session
        return request_json(f"{self.base_url}{path}", body=body, headers=headers)

    def set_clock(self, operator_token: str, now: str) -> Response:
        """Demo narrator only: ``POST /demo/clock`` with the operator's token (section 4)."""
        return self._post("/demo/clock", {"now": now}, operator_token, None)

    def open_session(self, token: str) -> Response:
        return self._post("/sessions", {}, token, None)

    def call_tool(
        self, token: str, session: str | None, tool: str, args: Mapping[str, object]
    ) -> Response:
        return self._post("/tools/call", {"tool": tool, "args": args}, token, session)

    def approve(self, token: str, request_id: str) -> Response:
        body: dict[str, object] = {"request_id": request_id}
        signature = lab_approval(self._lookups.get((token, request_id), {}))
        if signature is not None:
            body["signature"] = signature
        return self._post("/approvals", body, token, None)

    def elevate(self, token: str, agent: str) -> Response:
        body: dict[str, object] = {"agent": agent}
        signature = self._elevation_signature(token, agent)
        if signature is not None:
            body["signature"] = signature
        return self._post("/elevations", body, token, None)

    def _elevation_signature(self, token: str, agent: str) -> dict[str, str] | None:
        """The lab signature over the agent's current session, or None (then the gateway refuses
        the elevation as unsigned; a backend with no such lookup, bare Slopify, ignores it)."""
        try:
            lookup = self._send("/pending", {"agent": agent}, token, None)
        except ClientError:
            return None
        return lab_elevation(lookup.body) if lookup.status == 200 else None

    def pending(self, token: str, request_id: str) -> Response:
        """``POST /pending``: what the gateway holds under ``request_id`` (engineers only)."""
        response = self._post("/pending", {"request_id": request_id}, token, None)
        self._lookups[(token, request_id)] = response.body
        return response
