"""`clausewall audit verify|show|check`: verify, print or re-check an audit log (key: env)."""

import argparse
import os
import sys
from pathlib import Path

from clausewall.auditcheck import AuditCheckInputError, check_log, render
from clausewall.gateway.audit import AuditError, AuditLine, ChainScan, scan_log

RECEIPT_KEY_ENV = "CLAUSEWALL_RECEIPT_KEY"
_DECISION_LABELS = {"allow": "ALLOW", "deny": "DENY", "require_approval": "HOLD"}
_ROW = "{:>4} {:8} {:8} {:6} {:20} {:13} {}"


def _scan_with_env_key(path: Path) -> ChainScan | None:
    """The verified scan of ``path``, or None after printing why there is none."""
    key = os.environ.get(RECEIPT_KEY_ENV, "")
    if not key:
        print(f"{RECEIPT_KEY_ENV} is not set", file=sys.stderr)
        return None
    try:
        scan = scan_log(path, key)
    except AuditError as exc:
        print(f"audit log unreadable: {exc}", file=sys.stderr)
        return None
    for problem in scan.problems:
        print(problem)
    if scan.problems:
        print(f"FAILED: {len(scan.problems)} problems in {path}")
        return None
    return scan


def _audit_verify(args: argparse.Namespace) -> int:
    scan = _scan_with_env_key(args.path)
    if scan is None:
        return 1
    print(f"OK: {len(scan.lines)} lines, head {scan.head}")
    return 0


def _id(uid: object) -> str:
    """``Environment::prod-checkout`` -> ``prod-checkout``; None -> ``-``."""
    return "-" if uid is None else str(uid).rpartition("::")[2]


def _outcome(line: AuditLine) -> str:
    event, grant, clauses = line["event"], line.get("grant"), line["clauses"]
    if event == "decision" and isinstance(clauses, list):
        parts = (_DECISION_LABELS[str(line["decision"])], line["reason"], ",".join(clauses))
        return " ".join(str(part) for part in parts if part)
    if event == "result":
        return "ok" if line["ok"] else f"error {line['error']}"
    if event == "grant" and isinstance(grant, dict):
        if grant["type"] == "approval":
            return f"{grant['request_id']} by {grant['approver']}"
        return f"{grant['agent']} in {str(grant['session_id'])[:10]}"
    if event == "session":
        ended = line["ended_session_id"]
        return f"new {str(line['session_id'])[:10]}" + (f" ends {str(ended)[:10]}" if ended else "")
    sha = str(line["bundle_sha256"])[:12]
    return f"loaded {sha}" if line["ok"] else f"FAILED {line['reason']} {sha}"


def _render(lines: tuple[AuditLine, ...]) -> tuple[str, ...]:
    """One row per line under a header; a ``-- date`` row whenever the date changes."""
    rows = [_ROW.format("seq", "time", "event", "who", "tool", "target", "outcome")]
    previous_date = ""
    for line in lines:
        date, _, time = str(line["ts"]).partition("T")
        if date != previous_date:
            rows.append(f"-- {date}")
            previous_date = date
        cells = (line["event"], _id(line["principal"]), line["tool"] or "-", _id(line["resource"]))
        rows.append(_ROW.format(line["seq"], time.rstrip("Z"), *cells, _outcome(line)))
    return tuple(rows)


def _audit_show(args: argparse.Namespace) -> int:
    scan = _scan_with_env_key(args.path)
    if scan is None:
        return 1
    lines = tuple(line for line in scan.lines if args.receipt in (None, line["receipt_id"]))
    if not lines:
        print(f"no audit lines for receipt {args.receipt}", file=sys.stderr)
        return 1
    print("\n".join(_render(lines)))
    return 0


DEFAULT_BUNDLE = Path("build/demo-bundle")


def _audit_check(args: argparse.Namespace) -> int:
    """0: no violations; 1: violations; 2: unreadable log, bundle, evidence or missing key."""
    key = os.environ.get(RECEIPT_KEY_ENV, "")
    if not key:
        print(f"{RECEIPT_KEY_ENV} is not set", file=sys.stderr)
        return 2
    bundle: Path = args.bundle
    evidence: Path = args.evidence or bundle.with_name(bundle.name + ".evidence")
    try:
        report = check_log(args.path, key.encode("utf-8"), bundle, evidence)
    except AuditCheckInputError as exc:
        print(f"cannot check: {exc}", file=sys.stderr)
        return 2
    print(render(report, args.path))
    return 0 if report.ok else 1


def add_audit_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    audit = commands.add_parser("audit", help="verify or show an audit log (key from env)")
    actions = audit.add_subparsers(dest="audit_command", metavar="ACTION", required=True)
    verify = actions.add_parser("verify", help="check hashes, links, seq and signatures")
    verify.add_argument("path", type=Path)
    verify.set_defaults(run=_audit_verify)
    show = actions.add_parser("show", help="print a verified log, one event per line")
    show.add_argument("path", type=Path)
    show.add_argument("--receipt", help="only the lines of this receipt_id")
    show.set_defaults(run=_audit_show)
    check = actions.add_parser(
        "check", help="re-derive every rule for every executed call, from the log alone"
    )
    check.add_argument("path", type=Path)
    check.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE, help="bundle directory")
    check.add_argument(
        "--evidence", type=Path, help="compiled IR directory (default: <bundle>.evidence)"
    )
    check.set_defaults(run=_audit_check)
