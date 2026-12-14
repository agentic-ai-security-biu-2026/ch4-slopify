"""`clausewall pending`, `clausewall approve <request_id>`, `clausewall elevate <agent>`: an
engineer's view of what is held, and the two keys.

Tiny HTTP clients for the gateway's endpoints (docs/CONTRACTS.md sections 2.3, 2.4, 2.7). The
bearer token is read ONLY from the environment, never from the command line, so it does not end
up in shell history or in the process list. `approve` first shows what the request really is,
as the gateway holds it (what a SQL call is evaluated as and why, first and in capitals; tool,
environment and tier, who asked, args, which rules held it), and on a terminal asks before
approving; `--yes` skips the question for scripts, but never over args that were cut for length:
`--full` (also `clausewall pending <id> --full`) shows them whole. Everything the gateway sends
back is printed with non-printable characters escaped. `approve` signs exactly the record it
showed with the engineer's Ed25519 key (`--key`, else $CLAUSEWALL_SIGNING_KEY, else their lab
key), at the gateway time the lookup named: the token alone approves nothing. Exit 0 on success,
else 1.
"""

import argparse
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from clausewall.gateway.upstream import UpstreamError, post_json
from clausewall.printable import printable
from clausewall.signing import SigningError, approver_key, sign_approval

URL_ENV = "CLAUSEWALL_URL"
TOKEN_ENV = "CLAUSEWALL_ENGINEER_TOKEN"
DEFAULT_URL = "http://127.0.0.1:8100"
TIMEOUT_SECONDS = 15
YES = frozenset({"y", "yes"})


def _safe(value: object) -> str:
    """``value`` as text with control, format (bidi) and other non-printable characters escaped."""
    return printable(value)


def _listing(values: object) -> str:
    return ", ".join(map(_safe, values)) if isinstance(values, list) and values else "-"


def _approvals(record: Mapping[str, object]) -> str:
    """Approvers with the time of each approval: an old one may no longer count."""
    times = record.get("approved_at")
    if not isinstance(times, Mapping) or not times:
        return _listing(record.get("approved_by"))
    return ", ".join(f"{_safe(engineer)} at {_safe(at)}" for engineer, at in times.items())


def _evaluated(record: Mapping[str, object]) -> list[str]:
    """The line that says what the gateway really evaluates: a SQL call held as another tool
    ("DELETE with no WHERE" under db_write is held as drop_database), first and in capitals."""
    evaluated = record.get("evaluated_as")
    if not evaluated:
        return []
    because = record.get("evaluated_because")
    reason = _safe(because) if because else "reason not given"
    return [
        f"  EVALUATED AS {_safe(evaluated)}: {reason} "
        f"(called as {_safe(record.get('tool'))}; the rules for {_safe(evaluated)} apply)"
    ]


def _cut_note(record: Mapping[str, object]) -> str:
    if not record.get("args_truncated"):
        return ""
    omitted = record.get("args_omitted_chars")
    shown = f"{_safe(omitted)} chars" if isinstance(omitted, int) else "part"
    return (
        f"\n  ARGS CUT     {shown} not shown above; args_sha256 covers all. See them whole: "
        f"clausewall pending {_safe(record.get('request_id'))} --full"
    )


def render_request(record: Mapping[str, object]) -> str:
    """What an engineer sees before approving one held request: what it is evaluated as first,
    then the call; long args cut with a note saying how to see them whole."""
    env = record.get("environment")
    tier = record.get("tier") or "tier unknown"
    target = f"{_safe(env)} ({_safe(tier)})" if env else _safe(record.get("resource"))
    clauses = _listing(record.get("clauses"))
    return "\n".join(
        (
            f"request {_safe(record.get('request_id'))}",
            *_evaluated(record),
            f"  tool         {_safe(record.get('tool'))}",
            f"  environment  {target}",
            f"  asked by     {_safe(record.get('requester'))}",
            f"  held at      {_safe(record.get('held_at'))} by {clauses} "
            f"({_listing(record.get('policy_ids'))})",
            f"  args         {_safe(record.get('args'))}{_cut_note(record)}",
            f"  args_sha256  {_safe(record.get('args_sha256'))}",
            f"  approved by  {_approvals(record)}",
        )
    )


def _denial(status: int, body: object) -> str:
    if not isinstance(body, Mapping):
        return f"ERROR HTTP {status}: the gateway answered something that is not JSON"
    receipt = f"(receipt {_safe(body.get('receipt_id'))})"
    if body.get("denied") is True:
        return f"DENY {_safe(body.get('reason'))} clauses={_listing(body.get('clauses'))} {receipt}"
    return f"ERROR HTTP {status}: {_safe(body.get('error'))}"


def _describe(command: str, status: int, body: object) -> tuple[bool, str]:
    """(allowed, what to print) for a grant reply."""
    if not (isinstance(body, Mapping) and status == 200 and body.get("decision") == "allow"):
        return False, _denial(status, body)
    receipt = f"(receipt {_safe(body.get('receipt_id'))})"
    if command == "approve":
        what = f"approval of {_safe(body.get('request_id'))} by {_safe(body.get('approver'))}"
        line = f"ALLOW {what} at {_safe(body.get('issued_at'))} {receipt}"
        request = body.get("request")
        if isinstance(request, Mapping):
            line += "\napproved, as the gateway holds it:\n" + render_request(request)
        return True, line
    what = f"elevation of {_safe(body.get('agent'))} in session {_safe(body.get('session_id'))}"
    return True, f"ALLOW {what} at {_safe(body.get('granted_at'))} {receipt}"


class _Gateway:
    def __init__(self, args: argparse.Namespace) -> None:
        self.url = (args.url or os.environ.get(URL_ENV) or DEFAULT_URL).rstrip("/")
        self.token = os.environ.get(TOKEN_ENV, "")

    def post(self, path: str, payload: Mapping[str, object]) -> tuple[int, object]:
        headers = {"Authorization": f"Bearer {self.token}"}
        return post_json(f"{self.url}{path}", payload, headers, TIMEOUT_SECONDS)


def _run(args: argparse.Namespace, action: Callable[[_Gateway], int]) -> int:
    gateway = _Gateway(args)
    if not gateway.token:
        print(f"ERROR {TOKEN_ENV} is not set (the token is never taken from arguments)")
        return 1
    try:
        return action(gateway)
    except UpstreamError as exc:
        print(f"ERROR cannot reach the gateway at {gateway.url}: {exc}", file=sys.stderr)
        return 1


def _requests(status: int, body: object) -> list[Mapping[str, object]] | None:
    if status != 200 or not isinstance(body, Mapping) or body.get("decision") != "allow":
        return None
    listed = body.get("requests")
    return [r for r in listed if isinstance(r, Mapping)] if isinstance(listed, list) else None


def _lookup(args: argparse.Namespace) -> dict[str, object]:
    body: dict[str, object] = {"request_id": args.request_id}
    if args.full:
        body["full"] = True
    return body


def _pending(args: argparse.Namespace) -> int:
    def action(gateway: _Gateway) -> int:
        if args.full and args.request_id is None:
            print("ERROR --full shows one request: name it (clausewall pending <id> --full)")
            return 1
        status, body = gateway.post("/pending", {} if args.request_id is None else _lookup(args))
        records = _requests(status, body)
        if records is None:
            print(_denial(status, body), file=sys.stderr)
            return 1
        print("\n\n".join(map(render_request, records)) if records else "nothing is held")
        return 0

    return _run(args, action)


def _confirmed(args: argparse.Namespace, record: Mapping[str, object]) -> bool:
    """Approve only what was shown: never ``--yes`` over args that were cut (``--full`` first);
    on a terminal, ask (and say when part of the args was not shown)."""
    cut = record.get("args_truncated") is True
    if args.yes:
        if cut:
            print(
                "ERROR the args shown are cut: --yes approves only a call shown whole "
                "(add --full); nothing approved",
                file=sys.stderr,
            )
        return not cut
    if not sys.stdin.isatty():
        print("ERROR not a terminal: nothing approved (pass --yes to approve)", file=sys.stderr)
        return False
    question = "Approve exactly this request?"
    if cut:
        question = "Part of the args was NOT shown (rerun with --full). Approve anyway?"
    return input(f"{question} [y/N] ").strip().casefold() in YES


def _approve(args: argparse.Namespace) -> int:
    """Look the request up, show it, confirm, approve: the engineer never approves blind."""

    def action(gateway: _Gateway) -> int:
        status, body = gateway.post("/pending", _lookup(args))
        records = _requests(status, body)
        if not records:
            print(_denial(status, body), file=sys.stderr)
            return 1
        print(render_request(records[0]))
        if not _confirmed(args, records[0]):
            print("not approved", file=sys.stderr)
            return 1
        try:
            signature = _signature(args, body, records[0])
        except SigningError as exc:
            print(f"ERROR {exc}; nothing approved", file=sys.stderr)
            return 1
        target = {"request_id": args.request_id, "signature": signature}
        allowed, line = _describe("approve", *gateway.post("/approvals", target))
        print(line, file=sys.stdout if allowed else sys.stderr)
        return 0 if allowed else 1

    return _run(args, action)


def _signature(
    args: argparse.Namespace, lookup: object, record: Mapping[str, object]
) -> dict[str, str]:
    """Sign exactly the record shown, as the engineer the gateway named, at its time."""
    if not isinstance(lookup, Mapping) or not isinstance(lookup.get("viewer"), str):
        raise SigningError("the gateway did not say who is approving")
    key = approver_key(str(lookup["viewer"]), args.key)
    return sign_approval(lookup, record, key)


def _elevate(args: argparse.Namespace) -> int:
    def action(gateway: _Gateway) -> int:
        allowed, line = _describe("elevate", *gateway.post("/elevations", {"agent": args.agent}))
        print(line, file=sys.stdout if allowed else sys.stderr)
        return 0 if allowed else 1

    return _run(args, action)


def add_grant_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    pending = commands.add_parser(
        "pending",
        help=f"list the requests held for approval, or show one; token from ${TOKEN_ENV}",
    )
    pending.add_argument("request_id", nargs="?", help="show only this request")
    approve = commands.add_parser(
        "approve",
        help=f"show a held tool call, then approve it (one of two keys); token from ${TOKEN_ENV}",
    )
    approve.add_argument("request_id")
    approve.add_argument(
        "--yes",
        action="store_true",
        help="do not ask (for scripts); refused when the args shown are cut, unless --full",
    )
    for parser in (pending, approve):
        parser.add_argument(
            "--full", action="store_true", help="show the request's args whole, however long"
        )
    approve.add_argument(
        "--key",
        type=Path,
        help="your Ed25519 private key (PEM); default $CLAUSEWALL_SIGNING_KEY, else your lab key",
    )
    elevate = commands.add_parser(
        "elevate",
        help=f"grant the agent a 15-minute elevation in its session; token from ${TOKEN_ENV}",
    )
    elevate.add_argument("agent")
    for parser, run in ((pending, _pending), (approve, _approve), (elevate, _elevate)):
        parser.add_argument("--url", help=f"gateway URL (default ${URL_ENV} or {DEFAULT_URL})")
        parser.set_defaults(run=run)
