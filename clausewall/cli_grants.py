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
key), at the gateway time the lookup named: the token alone approves nothing. It signs only what
it could check: args shown whole that hash to `args_sha256`, a resource that is the environment
shown, and an `evaluated_as` it reads the same way itself (`clausewall.gateway.sql_reading`); a
gateway that shows one call and asks for a signature over another is refused. `elevate` looks up
the agent's current session (`POST /pending {"agent"}`) and signs it the same way. The token and
signatures go only over https, or plain http to this machine or the compose service `gateway`
(`--insecure-http` to override). Exit 0 on success, else 1.
"""

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import urlsplit

from clausewall.canonical import CanonicalJsonError, sha256_json
from clausewall.gateway.sql_reading import UnreadableSqlError, evaluation
from clausewall.gateway.upstream import UpstreamError, post_json
from clausewall.printable import printable
from clausewall.signing import SigningError, approver_key, sign_approval, sign_elevation

URL_ENV = "CLAUSEWALL_URL"
TOKEN_ENV = "CLAUSEWALL_ENGINEER_TOKEN"
DEFAULT_URL = "http://127.0.0.1:8100"
TIMEOUT_SECONDS = 15
YES = frozenset({"y", "yes"})
# Hosts plain http may reach: this machine, and the gateway's service name in compose.yaml.
PLAIN_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "gateway"})
PLATFORM_RESOURCE = "Platform::slopify"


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


def url_problem(url: str, insecure_http: bool = False) -> str | None:
    """Why a token must not be sent to ``url``: only https, or plain http to ``PLAIN_HTTP_HOSTS``
    (or anywhere with ``insecure_http``)."""
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return None
    if (
        parts.scheme == "http"
        and parts.hostname
        and (insecure_http or parts.hostname in PLAIN_HTTP_HOSTS)
    ):
        return None
    return (
        f"{_safe(url)} is not https (plain http only to {', '.join(sorted(PLAIN_HTTP_HOSTS))}; "
        "--insecure-http to send the token anyway)"
    )


def _run(args: argparse.Namespace, action: Callable[[_Gateway], int]) -> int:
    gateway = _Gateway(args)
    problem = url_problem(gateway.url, getattr(args, "insecure_http", False))
    if problem is not None:
        print(f"ERROR {problem}; nothing sent", file=sys.stderr)
        return 1
    if not gateway.token:
        print(
            f"ERROR {TOKEN_ENV} is not set (the token is never taken from arguments)",
            file=sys.stderr,
        )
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
            print(
                "ERROR --full shows one request: name it (clausewall pending <id> --full)",
                file=sys.stderr,
            )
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


def _shown_args(record: Mapping[str, object]) -> dict[str, object]:
    """The args as shown, whole and hashing to ``args_sha256``, else SigningError."""
    text, digest = record.get("args"), record.get("args_sha256")
    if record.get("args_truncated") is not False or not isinstance(text, str):
        raise SigningError("the args were not shown whole (rerun with --full)")
    try:
        parsed: object = json.loads(text)
        args = dict(parsed) if isinstance(parsed, dict) else None
        whole = args is not None and sha256_json(args) == digest
    except (ValueError, CanonicalJsonError):
        args, whole = None, False
    if args is None or not whole:
        raise SigningError("the args shown do not hash to the args_sha256 the signature covers")
    return args


def check_shown(record: Mapping[str, object]) -> None:
    """Refuse (SigningError) to sign a record whose signed fields are not what was shown: the
    args whole and hashing to ``args_sha256``; the resource the environment shown (or the
    platform when none is); ``evaluated_as`` (and why) as this machine reads the SQL itself."""
    args = _shown_args(record)
    env, resource, tool = record.get("environment"), record.get("resource"), record.get("tool")
    expected = PLATFORM_RESOURCE if env is None else f"Environment::{env}"
    if not isinstance(env, str | None) or resource != expected:
        raise SigningError(f"the resource {_safe(resource)} is not the environment shown")
    if not isinstance(tool, str):
        raise SigningError("the request names no tool")
    try:
        read = evaluation(tool, args)
    except UnreadableSqlError as exc:
        raise SigningError(f"the SQL shown cannot be read here: {exc}") from exc
    own = read.tool == tool
    mine = (None, None) if own else (read.tool, read.because)
    if (record.get("evaluated_as"), record.get("evaluated_because")) != mine:
        raise SigningError(
            f"the gateway says it evaluates the call as {_safe(record.get('evaluated_as'))}; "
            f"read here it is {_safe(mine[0] or tool)}"
        )


def _signature(
    args: argparse.Namespace, lookup: object, record: Mapping[str, object]
) -> dict[str, str]:
    """Sign exactly the record shown, as the engineer the gateway named, at its time, once its
    signed fields are checked against what was shown (``check_shown``)."""
    if not isinstance(lookup, Mapping) or not isinstance(lookup.get("viewer"), str):
        raise SigningError("the gateway did not say who is approving")
    check_shown(record)
    key = approver_key(str(lookup["viewer"]), args.key)
    return sign_approval(lookup, record, key)


def _elevate(args: argparse.Namespace) -> int:
    """Look up the agent's current session, sign it, elevate: the token alone elevates nothing."""

    def action(gateway: _Gateway) -> int:
        status, lookup = gateway.post("/pending", {"agent": args.agent})
        if not (
            isinstance(lookup, Mapping) and status == 200 and lookup.get("decision") == "allow"
        ):
            print(_denial(status, lookup), file=sys.stderr)
            return 1
        try:
            if lookup.get("agent") != args.agent or not isinstance(lookup.get("viewer"), str):
                raise SigningError("the gateway answered for another agent or named no engineer")
            signature = sign_elevation(lookup, approver_key(str(lookup["viewer"]), args.key))
        except SigningError as exc:
            print(f"ERROR {exc}; nothing elevated", file=sys.stderr)
            return 1
        print(
            f"elevating {_safe(args.agent)} in session {_safe(lookup.get('session_id'))} "
            f"(bundle {_safe(lookup.get('bundle_sha256'))}), signed by {_safe(lookup['viewer'])}"
        )
        body = {"agent": args.agent, "signature": signature}
        allowed, line = _describe("elevate", *gateway.post("/elevations", body))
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
    elevate = commands.add_parser(
        "elevate",
        help=f"grant the agent a 15-minute elevation in its session; token from ${TOKEN_ENV}",
    )
    elevate.add_argument("agent")
    for parser in (approve, elevate):
        parser.add_argument(
            "--key",
            type=Path,
            help="your Ed25519 private key (PEM); default $CLAUSEWALL_SIGNING_KEY, else lab key",
        )
    for parser, run in ((pending, _pending), (approve, _approve), (elevate, _elevate)):
        parser.add_argument("--url", help=f"gateway URL (default ${URL_ENV} or {DEFAULT_URL})")
        parser.add_argument(
            "--insecure-http",
            action="store_true",
            help="allow plain http to a host other than this machine or the compose gateway",
        )
        parser.set_defaults(run=run)
