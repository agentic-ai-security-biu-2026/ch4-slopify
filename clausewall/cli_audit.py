"""`clausewall audit verify|show|check|adopt`: verify, print, re-check or adopt an audit log.

The key comes from the environment. ``verify`` and ``check`` compare the log with its signed
anchors (residual R7): by default the gateway's anchor file for that log when it exists (the one
beside it, ``<log>.anchors``, or ``CLAUSEWALL_AUDIT_ANCHOR_PATH`` when the log is the gateway's
own ``CLAUSEWALL_AUDIT_PATH``); ``--anchor FILE`` names a copy kept elsewhere, ``--no-anchor``
skips them. A log with no anchor file to check, empty or not, is refused (exit 1) unless
``--no-anchor`` is given: adopt a non-empty one first (``clausewall audit adopt``).

Anchors do not catch a log rolled back *together with* them. A separate witness does: both
commands compare the log with it (``--witness``, ``cli_audit_witness``), and say loudly when there
is none."""

import argparse
import os
import sys
from pathlib import Path

from clausewall.auditcheck import AuditCheckInputError, WitnessEvidence, check_log, render
from clausewall.cli_audit_witness import (
    NO_WITNESS,
    WitnessChoice,
    add_witness_options,
    choose_witness,
    confirm,
    describe,
    obtain,
)
from clausewall.gateway import anchor as anchors
from clausewall.gateway.audit import AuditError, AuditLine, ChainScan, scan_log
from clausewall.printable import printable
from clausewall.signed_link import decode_key
from clausewall.witness.protocol import WitnessError

RECEIPT_KEY_ENV = "CLAUSEWALL_RECEIPT_KEY"
AUDIT_PATH_ENV = "CLAUSEWALL_AUDIT_PATH"
ANCHOR_PATH_ENV = "CLAUSEWALL_AUDIT_ANCHOR_PATH"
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


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def default_anchor_path(log: Path) -> Path:
    """The gateway's anchor file for ``log``: ``CLAUSEWALL_AUDIT_ANCHOR_PATH`` when ``log`` is
    ``CLAUSEWALL_AUDIT_PATH`` (compose keeps them on separate volumes), else ``<log>.anchors``."""
    audit, anchor = os.environ.get(AUDIT_PATH_ENV), os.environ.get(ANCHOR_PATH_ENV)
    if audit and anchor and _same_file(log, Path(audit)):
        return Path(anchor)
    return anchors.default_anchor_path(log)


def _choose_anchor(args: argparse.Namespace) -> tuple[Path | None, str | None]:
    """The anchor file to check against, and a note saying where it came from (None: --anchor)."""
    if args.no_anchor:
        return None, "anchors: not checked (--no-anchor); a cut log cannot be detected (R7)"
    if args.anchor is not None:
        return args.anchor, None
    found = default_anchor_path(args.path)
    if found.exists():
        return found, (
            f"anchors: {found} (the gateway's anchor file for this log, used by default; "
            "--anchor FILE for a copy kept elsewhere, --no-anchor to skip)"
        )
    return None, f"anchors: none at {found}; a cut log cannot be detected (R7): pass --anchor FILE"


def _unanchored_problem(args: argparse.Namespace) -> str | None:
    """A log with no anchor file to check it against (none given, none beside it) is a problem,
    not a note: deleting the anchor file with the log's tail must not
    make a cut log verify, and an empty log is exactly what deleting or emptying both files
    leaves. ``--no-anchor`` opts out; a log adopted with ``clausewall audit adopt`` has its
    anchor file again, and the gateway writes a genesis anchor for the log it starts."""
    if args.no_anchor or args.anchor is not None or args.witness:
        return None  # an explicit witness is stronger evidence than the missing anchors
    found = default_anchor_path(args.path)
    try:
        empty_log = args.path.stat().st_size == 0
    except OSError:
        return None  # unreadable: the chain check says so
    if found.exists():
        return None
    if empty_log:
        return (
            f"no anchor file for this empty log ({found} is missing): deleting or emptying the "
            "log together with its anchor file leaves exactly this, so an empty log proves "
            "nothing. Pass --anchor FILE (a copy kept elsewhere) or --no-anchor to check the "
            "chain alone"
        )
    return (
        f"no anchor file for this non-empty log ({found} is missing): a log cut together with "
        "its anchor file looks the same, so it is not trusted. Pass --anchor FILE (a copy kept "
        f"elsewhere), adopt the log as it is (`clausewall audit adopt {args.path}`), or "
        "--no-anchor to check the chain alone"
    )


def _read_anchors(path: Path) -> anchors.AnchorScan | str:
    """Read before the log, so an anchor written meanwhile never covers lines not yet read."""
    key = os.environ.get(RECEIPT_KEY_ENV, "").encode("utf-8")
    try:
        return anchors.read_anchors(path, key, required=True)
    except OSError as exc:
        return f"anchor file unreadable: {exc}"


def _anchor_problems(scan: ChainScan, found: anchors.AnchorScan | str) -> tuple[str, ...]:
    """Why the verified log is behind ``found`` (an empty anchor file is a problem)."""
    if isinstance(found, str):
        return (found,)
    empty = () if found.anchors or found.problems else ("the anchor file holds no anchors",)
    heads = [str(line["hash"]) for line in scan.lines]
    return (*found.problems, *empty, *anchors.behind(found.anchors, heads))


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _own_log(path: Path) -> bool:
    audit = os.environ.get(AUDIT_PATH_ENV)
    return bool(audit) and _same_file(path, Path(str(audit)))


def _witness_of(args: argparse.Namespace) -> tuple[WitnessChoice, WitnessEvidence] | None:
    """The witness to compare with and its answer; None without one. Raises WitnessError."""
    choice = choose_witness(args, _own_log(args.path))
    return None if choice is None else (choice, obtain(choice))


def _audit_verify(args: argparse.Namespace) -> int:
    """The witness first (its answer is fetched before the log is read), then the rest."""
    try:
        asked = _witness_of(args)
    except WitnessError as exc:
        print(printable(f"FAILED: {exc}"))
        return 1
    return _verify_log(args, asked)


def _verify_log(
    args: argparse.Namespace, asked: tuple[WitnessChoice, WitnessEvidence] | None
) -> int:
    anchor_path, note = _choose_anchor(args)
    found = None if anchor_path is None else _read_anchors(anchor_path)
    scan = _scan_with_env_key(args.path)
    if scan is None:
        return 1
    witnessed = NO_WITNESS
    if asked is not None:
        try:
            signed = confirm(asked[1], [str(line["hash"]) for line in scan.lines])
        except WitnessError as exc:
            print(printable(f"FAILED against the witness: {exc}"))
            return 1
        witnessed = describe(asked[0], signed, len(scan.lines))
    unanchored = _unanchored_problem(args)
    if unanchored is not None:  # one plain sentence; no "behind its anchors", no "anchors:" note
        print(printable(f"FAILED: {unanchored}"))
        return 1
    problems = () if found is None else _anchor_problems(scan, found)
    for problem in problems:
        print(printable(problem))
    if problems:
        print(f"FAILED: {args.path} is behind its anchors ({_plural(len(problems), 'problem')})")
    elif isinstance(found, anchors.AnchorScan) and found.newest is not None:
        newest = found.newest
        print(
            f"OK: {len(scan.lines)} lines, head {scan.head}; "
            f"anchored up to line {newest.line_count} ({newest.ts})"
        )
    else:
        print(f"OK: {len(scan.lines)} lines, head {scan.head}")
    if note:
        print(printable(note))
    if not problems:
        print(printable(witnessed))
    return 1 if problems else 0


def _audit_adopt(args: argparse.Namespace) -> int:
    """Accept a non-empty log that has no anchors as it is: write its first anchor."""
    target: Path = args.anchor or default_anchor_path(args.path)
    found = _read_anchors(target) if target.exists() else anchors.AnchorScan((), ())
    if isinstance(found, str) or found.anchors or found.problems:
        why = found if isinstance(found, str) else "it already holds anchor lines"
        print(f"refused: {target}: {why}; nothing to adopt", file=sys.stderr)
        return 1
    scan = _scan_with_env_key(args.path)
    if scan is None:
        return 1
    bundle = scan.lines[-1].get("bundle_sha256") if scan.lines else None
    made = anchors.Anchor(
        len(scan.lines), scan.head, anchors.now_text(), bundle if isinstance(bundle, str) else None
    )
    key = os.environ.get(RECEIPT_KEY_ENV, "").encode("utf-8")
    try:
        anchors.append_anchor(target, made, key)
    except OSError as exc:
        print(f"cannot write anchor file {target}: {exc}", file=sys.stderr)
        return 1
    print(
        f"ADOPTED: {args.path} as it is ({len(scan.lines)} lines, head {scan.head}); first "
        f"anchor written to {target} at {made.ts}. Anything removed from this log before now "
        "cannot be detected; record this anchor where the gateway host cannot write."
    )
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


def _tool(line: AuditLine) -> str:
    """The tool, or for a name outside the catalog (never logged) its length and hash."""
    if line["tool"]:
        return str(line["tool"])
    if line.get("tool_sha256"):
        return f"?{line.get('tool_length')}ch:{str(line['tool_sha256'])[:8]}"
    return "-"


def _render(lines: tuple[AuditLine, ...]) -> tuple[str, ...]:
    """One row per line under a header; a ``-- date`` row whenever the date changes. Every field
    is printed with non-printable characters escaped (``printable``): a log line is the caller's
    text in part, and a raw ESC, CR or LF would let it forge rows."""
    rows = [_ROW.format("seq", "time", "event", "who", "tool", "target", "outcome")]
    previous_date = ""
    for line in lines:
        date, _, time = str(line["ts"]).partition("T")
        if date != previous_date:
            rows.append(f"-- {printable(date)}")
            previous_date = date
        cells = (line["event"], _id(line["principal"]), _tool(line), _id(line["resource"]))
        row = (line["seq"], time.rstrip("Z"), *cells, _outcome(line))
        rows.append(_ROW.format(*map(printable, row)))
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


CHECKER_KEY_ENV = "CLAUSEWALL_CHECKER_PUBKEY"
DEFAULT_BUNDLE = Path("build/demo-bundle")
ANCHOR_HELP = (
    "an anchor file to check against, e.g. a copy kept off the gateway host (default: the "
    "gateway's own for this log, <log>.anchors, when it exists): refuse a log that is shorter "
    "than, or different from, what any anchor records"
)
NO_ANCHOR_HELP = "do not check anchors, even the gateway's own beside the log"


def _checker_key(args: argparse.Namespace) -> bytes | None:
    text = args.checker_key or os.environ.get(CHECKER_KEY_ENV, "")
    try:
        return decode_key(text) if text else None
    except ValueError as exc:
        raise AuditCheckInputError(f"the pinned checker key is {exc}") from exc


def _audit_check(args: argparse.Namespace) -> int:
    """0: no violations; 1: violations; 2: unreadable log, bundle, evidence or missing key."""
    key = os.environ.get(RECEIPT_KEY_ENV, "")
    if not key:
        print(f"{RECEIPT_KEY_ENV} is not set", file=sys.stderr)
        return 2
    bundle: Path = args.bundle
    evidence: Path = args.evidence or bundle.with_name(bundle.name + ".evidence")
    anchor_path, note = _choose_anchor(args)
    try:
        asked = _witness_of(args)
        proof = None if asked is None else asked[1]
        report = check_log(
            args.path, key.encode("utf-8"), bundle, evidence, anchor_path, proof, _checker_key(args)
        )
    except (AuditCheckInputError, WitnessError) as exc:
        print(f"cannot check: {exc}", file=sys.stderr)
        return 2
    print(render(report, args.path))
    if note:
        print(printable(note))
    if asked is None:
        print(NO_WITNESS)
    unanchored = _unanchored_problem(args)
    if unanchored is not None:
        print(printable(f"FAILED: {unanchored}"))
        return 1
    return 0 if report.ok else 1


def _anchor_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--anchor", type=Path, help=ANCHOR_HELP)
    group.add_argument("--no-anchor", action="store_true", help=NO_ANCHOR_HELP)
    add_witness_options(parser)


def add_audit_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    audit = commands.add_parser("audit", help="verify or show an audit log (key from env)")
    actions = audit.add_subparsers(dest="audit_command", metavar="ACTION", required=True)
    verify = actions.add_parser("verify", help="check hashes, links, seq and signatures")
    verify.add_argument("path", type=Path)
    _anchor_options(verify)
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
    _anchor_options(check)
    check.add_argument(
        "--checker-key",
        metavar="BASE64",
        help=f"the checker's pinned public key (default: ${CHECKER_KEY_ENV}): verify what it "
        "signed about safety checks and health",
    )
    check.set_defaults(run=_audit_check)
    adopt = actions.add_parser(
        "adopt",
        help="accept a log that has no anchors (older than anchors, or its anchor file lost) "
        "as it is: write its first anchor (stop the gateway first)",
    )
    adopt.add_argument("path", type=Path)
    adopt.add_argument(
        "--anchor", type=Path, help="anchor file to start (default: the gateway's for this log)"
    )
    adopt.set_defaults(run=_audit_adopt)
