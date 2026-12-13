"""`clausewall approve <request_id>` and `clausewall elevate <agent>`: an engineer's two keys.

Tiny HTTP clients for the gateway's grant endpoints (docs/CONTRACTS.md sections 2.3-2.4). The
bearer token is read ONLY from the environment, never from the command line, so it does not end
up in shell history or in the process list. Exit 0 when the gateway allowed the grant, else 1.
"""

import argparse
import os
import sys
from collections.abc import Mapping

from clausewall.gateway.upstream import UpstreamError, post_json

URL_ENV = "CLAUSEWALL_URL"
TOKEN_ENV = "CLAUSEWALL_ENGINEER_TOKEN"
DEFAULT_URL = "http://127.0.0.1:8100"
TIMEOUT_SECONDS = 15


def _describe(command: str, status: int, body: object) -> tuple[bool, str]:
    """(allowed, one line for the engineer)."""
    if not isinstance(body, Mapping):
        return False, f"ERROR HTTP {status}: the gateway answered something that is not JSON"
    receipt = f"(receipt {body.get('receipt_id')})"
    if status == 200 and body.get("decision") == "allow":
        if command == "approve":
            what = f"approval of {body.get('request_id')} by {body.get('approver')}"
            return True, f"ALLOW {what} at {body.get('issued_at')} {receipt}"
        what = f"elevation of {body.get('agent')} in session {body.get('session_id')}"
        return True, f"ALLOW {what} at {body.get('granted_at')} {receipt}"
    if body.get("denied") is True:
        clauses = ",".join(map(str, body.get("clauses") or [])) or "-"
        return False, f"DENY {body.get('reason')} clauses={clauses} {receipt}"
    return False, f"ERROR HTTP {status}: {body.get('error')}"


def _grant(args: argparse.Namespace, path: str, payload: dict[str, str]) -> int:
    token = os.environ.get(TOKEN_ENV, "")
    if not token:
        print(f"ERROR {TOKEN_ENV} is not set (the token is never taken from arguments)")
        return 1
    url = (args.url or os.environ.get(URL_ENV) or DEFAULT_URL).rstrip("/")
    headers = {"Authorization": f"Bearer {token}"}
    try:
        status, body = post_json(f"{url}{path}", payload, headers, TIMEOUT_SECONDS)
    except UpstreamError as exc:
        print(f"ERROR cannot reach the gateway at {url}: {exc}")
        return 1
    allowed, line = _describe(args.command, status, body)
    print(line, file=sys.stdout if allowed else sys.stderr)
    return 0 if allowed else 1


def _approve(args: argparse.Namespace) -> int:
    return _grant(args, "/approvals", {"request_id": args.request_id})


def _elevate(args: argparse.Namespace) -> int:
    return _grant(args, "/elevations", {"agent": args.agent})


def add_grant_commands(commands: argparse._SubParsersAction) -> None:
    for name, target, run, help_text in (
        ("approve", "request_id", _approve, "approve a held tool call (one of two keys)"),
        ("elevate", "agent", _elevate, "grant the agent a 15-minute elevation in its session"),
    ):
        parser = commands.add_parser(name, help=f"{help_text}; token from ${TOKEN_ENV}")
        parser.add_argument(target)
        parser.add_argument("--url", help=f"gateway URL (default ${URL_ENV} or {DEFAULT_URL})")
        parser.set_defaults(run=run)
