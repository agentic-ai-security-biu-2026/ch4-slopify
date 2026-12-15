"""`clausewall compile`, `try`, `signoff` and `test-bundle`, for the main parser.

Exit codes of `compile`: 0 bundle written, 1 a clause is refused or the input is unusable,
2 a rule is not signed off over its current back-translation, or a signed clause is no longer in
the runbook (until `signoff --remove` retires it), 3 a generated case failed against
the staged bundle (nothing is written). `test-bundle`: 0 every case passed, 1 the bundle or its
inputs are unusable, 3 a case failed. `try`: 0 the sentence reads as a rule, 1 it is refused.
"""

import argparse
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from clausewall.bundle import MANIFEST, BundleError
from clausewall.canonical import utc_text
from clausewall.cases import render_results
from clausewall.cases.gate import BuildResult, check_bundle, compile_runbook, evidence_dir
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import (
    RuleResult,
    compile_preview,
    definitions_preview,
    read_sentence,
    remove_signoff,
    sign_clause,
    sign_definitions,
)
from clausewall.compiler.clauses import ClauseError
from clausewall.compiler.ir import Signoff
from clausewall.compiler.removals import REMOVALS_NAME

DEFAULT_RUNBOOK = Path("policies/slopify-runbook.md")
DEFAULT_POLICIES = Path("policies")
DEFAULT_OUT = Path("build/demo-bundle")
_INPUT_ERRORS = (ClauseError, BundleError, OSError, ValueError)
CASES_FAILED = 3


def _indent(text: str) -> str:
    return "\n".join(f"    {line}" for line in text.rstrip("\n").splitlines())


def _ignored(ignored: Sequence[str]) -> list[str]:
    """One warning per paragraph of the rules section that belongs to no rule."""
    return [
        f"warning [ignored text] {text}\n    This text is in no rule, so nothing enforces it. If "
        "it limits or suspends a rule, write it in that rule's bullet."
        for text in ignored
    ]


def _status(rule: RuleResult) -> str:
    signoff = rule.rule.signoff
    if rule.problem is not None or not isinstance(signoff, Signoff):
        return f"NOT SIGNED ({rule.problem})"
    return f"approved by {signoff.signed_by} at {signoff.signed_at}"


def _report(result: BuildResult) -> list[str]:
    refused = {refusal.clause_id: refusal for refusal in result.refusals}
    rules = {r.rule.clause_id: r for r in result.rules}
    lines: list[str] = []
    for clause in result.clauses:
        lines.append(f"{clause.id} ({clause.file}:{clause.line}): {clause.text}")
        if clause.id in refused:
            lines.append(_indent(refused[clause.id].render()))
        else:
            rule = rules[clause.id]
            lines += [_indent(rule.text), f"    sign-off: {_status(rule)}"]
        lines.append("")
    return lines


def _summary(result: BuildResult, out: Path) -> tuple[list[str], int]:
    if result.refusals or result.problems:
        causes = []
        if result.refusals:
            causes.append(f"refused clauses: {', '.join(r.clause_id for r in result.refusals)}")
        if result.problems:
            count = len(result.problems)
            causes.append(f"{count} conflict{'s' if count > 1 else ''} between rules (below)")
        lines = [f"NOT BUILT: {'; '.join(causes)}"]
        lines += [f"  conflict [{p.slot}] {p.message}" for p in result.problems]
        return lines, 1
    if result.unsigned or result.orphaned:
        unsigned = ", ".join(f"{r.rule.clause_id} ({r.problem})" for r in result.unsigned)
        hint = "run `clausewall signoff <clause> --as <engineer>` for each"
        lines = [f"NOT BUILT: not signed off: {unsigned}; {hint}"] if unsigned else []
        if result.orphaned:
            gone = ", ".join(result.orphaned)
            lines.append(
                f"NOT BUILT: signed clauses no longer in the runbook: {gone}; if the rule is "
                "meant to go, run `clausewall signoff --remove <clause> --as <engineer>` for each "
                "(a signed removal; a missing or invalid one leaves the clause here)"
            )
        return lines, 2
    cases = render_results(result.cases).splitlines()
    if result.bundle_sha256 is None:
        return [*cases, "NOT BUILT: the bundle fails its generated cases (above)"], CASES_FAILED
    written = f"bundle written: {out}, sha256 {result.bundle_sha256}"
    return [f"cases: {cases[-1]}", f"IR and cases: {evidence_dir(out)}", written], 0


def _compile(args: argparse.Namespace) -> int:
    try:
        result = compile_runbook(Path.cwd(), args.runbook, args.policies_dir, args.out)
    except _INPUT_ERRORS as exc:
        print(f"NOT BUILT: {exc}")
        return 1
    summary, code = _summary(result, args.out)
    warnings = [f"warning [{w.slot}] {w.message}" for w in result.warnings]
    print("\n".join([*_report(result), *_ignored(result.ignored), *warnings, *summary]))
    return code


def _remove(args: argparse.Namespace) -> int:
    removed_at = utc_text(datetime.now(UTC))
    try:
        remove_signoff(
            Path.cwd(),
            args.runbook,
            args.policies_dir,
            args.clause_id,
            args.signer,
            removed_at,
            args.key,
        )
    except _INPUT_ERRORS as exc:
        print(f"NOT REMOVED: {exc}")
        return 1
    print(
        f"Retired the sign-off of {args.clause_id}: removal signed by {args.signer} at "
        f"{removed_at} with Ed25519 (recorded in {args.policies_dir / REMOVALS_NAME}; the "
        "sign-off stays in the store as the record of what was retired)."
    )
    return 0


def _show(args: argparse.Namespace) -> int:
    """Print what ``signoff`` would sign, signing nothing."""
    try:
        clause, result, ignored = compile_preview(
            Path.cwd(), args.runbook, args.policies_dir, args.clause_id
        )
    except _INPUT_ERRORS as exc:
        print(f"NOT SHOWN: {exc}")
        return 1
    print(f"Original ({clause.file}:{clause.line}):\n    {clause.text}")
    if args.full:
        print(f"Back-translation, whole:\n{_indent(result.text)}")
    print(f"Statement to sign:\n{_indent(result.statement)}")
    print("\n".join([f"Sign-off now: {_status(result)}", *_ignored(ignored)]))
    return 0


def _definitions(args: argparse.Namespace) -> int:
    """Show, or sign once for the policy set, the shared definitions rules bind by hash."""
    try:
        if args.show or args.signer is None:
            text, problem = definitions_preview(Path.cwd(), args.runbook, args.policies_dir)
            print(f"Definitions to sign:\n{_indent(text)}")
            print(f"Sign-off now: {'approved' if problem is None else f'NOT SIGNED ({problem})'}")
            return 0 if args.show else 1
        signed_at = utc_text(datetime.now(UTC))
        text = sign_definitions(
            Path.cwd(), args.runbook, args.policies_dir, args.signer, signed_at, args.key
        )
    except _INPUT_ERRORS as exc:
        print(f"NOT SIGNED: {exc}")
        return 1
    print(f"Signed definitions:\n{_indent(text)}")
    print(f"Signed by {args.signer} at {signed_at} with Ed25519 (exactly the text above).")
    return 0


def _signoff(args: argparse.Namespace) -> int:
    if args.definitions:
        return _definitions(args)
    if args.clause_id is None:
        print("NOT SIGNED: name a clause, or --definitions")
        return 1
    if args.show:
        return _show(args)
    if args.signer is None:
        print("NOT SIGNED: name the signer: --as <engineer>")
        return 1
    if args.remove:
        return _remove(args)
    signed_at = utc_text(datetime.now(UTC))
    try:
        signed = sign_clause(
            Path.cwd(),
            args.runbook,
            args.policies_dir,
            args.clause_id,
            args.signer,
            signed_at,
            args.key,
        )
    except _INPUT_ERRORS as exc:
        print(f"NOT SIGNED: {exc}")
        return 1
    clause = signed.clause
    print(f"Original ({clause.file}:{clause.line}):\n    {clause.text}")
    if args.full:
        whole = _indent(signed.text)
        print(f"Back-translation, whole (the detail is bound by its sha256):\n{whole}")
    print(f"Signed statement:\n{_indent(signed.statement)}")
    print(
        f"Signed by {args.signer} at {signed_at} with Ed25519 (exactly the statement above; "
        "the detail is bound by its sha256)."
    )
    if signed.ignored:
        print("\n".join(_ignored(signed.ignored)))
    return 0


def recorded_inputs(directory: Path) -> tuple[Path | None, Path | None]:
    """The runbook and policy directory a bundle's manifest records, where it names exactly one
    of each: the file its rules came from, and the directory of its ``tools.yaml``."""
    try:
        manifest = json.loads((directory / MANIFEST).read_bytes())
    except (OSError, ValueError):
        return None, None  # check_bundle reports an unreadable manifest itself
    rules = manifest.get("rules") if isinstance(manifest, dict) else None
    sources = manifest.get("sources") if isinstance(manifest, dict) else None
    files = {
        rule["source"].get("file")
        for rule in (rules.values() if isinstance(rules, dict) else ())
        if isinstance(rule, dict) and isinstance(rule.get("source"), dict)
    }
    tools = [Path(n).parent for n in (sources or {}) if Path(n).name == "tools.yaml"]
    runbook = Path(files.pop()) if len(files) == 1 and isinstance(next(iter(files)), str) else None
    return runbook, tools[0] if len(tools) == 1 else None


def _test_bundle(args: argparse.Namespace) -> int:
    runbook, policies = recorded_inputs(args.directory)
    runbook = args.runbook or runbook or DEFAULT_RUNBOOK
    policies = args.policies_dir or policies or DEFAULT_POLICIES
    try:
        results = check_bundle(Path.cwd(), runbook, policies, args.directory, args.sha256)
    except _INPUT_ERRORS as exc:
        print(f"NOT TESTED: {exc}")
        return 1
    print(render_results(results), end="")
    return 0 if all(result.passed for result in results) else CASES_FAILED


def _try(args: argparse.Namespace) -> int:
    """Read one sentence as a runbook bullet would be read; write and sign nothing."""
    sentence = args.sentence.strip()
    if not sentence or len(sentence.splitlines()) != 1:
        print("NOT TRIED: give exactly one rule sentence, on one line")
        return 1
    try:
        read = read_sentence(sentence, args.policies_dir)
    except _INPUT_ERRORS as exc:
        print(f"NOT TRIED: {exc}")
        return 1
    if isinstance(read, Refusal):
        print(f"Refused: {sentence}")
        print("\n".join(read.render().splitlines()[1:]))
        return 1
    print(f"Reads as a rule: {sentence}\n{_indent(read)}")
    print("This is the read-back an engineer would sign. Nothing was written or signed.")
    return 0


def _inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--runbook", type=Path, default=DEFAULT_RUNBOOK)
    parser.add_argument("--policies-dir", type=Path, default=DEFAULT_POLICIES)


def add_compiler_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add the compiler commands; handlers are `set_defaults(run=...)` returning an exit code."""
    build = commands.add_parser("compile", help="compile the runbook into a sealed, tested bundle")
    _inputs(build)
    build.add_argument("--out", type=Path, default=DEFAULT_OUT)
    build.set_defaults(run=_compile)
    attempt = commands.add_parser(
        "try", help="read one rule sentence: its read-back, or the question; writes nothing"
    )
    attempt.add_argument("sentence", help="one rule sentence, in quotes")
    attempt.add_argument("--policies-dir", type=Path, default=DEFAULT_POLICIES)
    attempt.set_defaults(run=_try)
    sign = commands.add_parser("signoff", help="sign a clause's current back-translation")
    sign.add_argument("clause_id", nargs="?")
    sign.add_argument(
        "--definitions",
        action="store_true",
        help="sign (or with --show, print) the shared definitions, once for the policy set",
    )
    sign.add_argument("--as", dest="signer", help="engineer id in the inventory")
    sign.add_argument(
        "--remove",
        action="store_true",
        help="retire the sign-off of a clause deleted on purpose (a signed removal, with --key)",
    )
    sign.add_argument(
        "--key",
        type=Path,
        help="the signer's Ed25519 private key (PEM); default $CLAUSEWALL_SIGNING_KEY, else the "
        "lab key when engineers.pub.yaml says lab: true",
    )
    sign.add_argument(
        "--full", action="store_true", help="also print the whole detail the statement binds"
    )
    sign.add_argument(
        "--show", action="store_true", help="print the statement a sign-off signs; sign nothing"
    )
    _inputs(sign)
    sign.set_defaults(run=_signoff)
    test = commands.add_parser(
        "test-bundle", help="run the cases regenerated from the bundle's pinned sources"
    )
    test.add_argument("directory", type=Path)
    test.add_argument("--sha256", help="expected bundle_sha256 pin (default: the manifest's own)")
    recorded = "default: the one the bundle's manifest records, else %s"
    test.add_argument("--runbook", type=Path, help=recorded % DEFAULT_RUNBOOK)
    test.add_argument("--policies-dir", type=Path, help=recorded % DEFAULT_POLICIES)
    test.set_defaults(run=_test_bundle)
