"""`clausewall bundle seal|verify|allowlist`: write or check a bundle (docs/CONTRACTS.md 8).

`allowlist` prints the verified tool catalog as the lab stub's `TOOL_ALLOWLIST` (section 1).
"""

import argparse
import sys
from pathlib import Path

from clausewall.bundle import BundleError, load_bundle, seal_bundle

DEFAULT_APPROVAL_MAX_AGE_SECONDS = 1800


def _seal(args: argparse.Namespace) -> int:
    parameters = {"approval_max_age_seconds": args.approval_max_age_seconds}
    try:
        print(seal_bundle(args.directory, parameters))
    except BundleError as exc:
        print(f"bundle invalid: {exc}", file=sys.stderr)
        return 1
    return 0


def _verify(args: argparse.Namespace) -> int:
    try:
        bundle = load_bundle(args.directory, args.sha256)
    except BundleError as exc:
        print(f"bundle invalid: {exc}", file=sys.stderr)
        return 1
    print(f"bundle ok: {bundle.sha256} ({len(bundle.annotations)} policies)")
    return 0


def _allowlist(args: argparse.Namespace) -> int:
    try:
        bundle = load_bundle(args.directory, args.sha256)
    except BundleError as exc:
        print(f"bundle invalid: {exc}", file=sys.stderr)
        return 1
    print(",".join(sorted(bundle.catalog.tools)))
    return 0


def add_bundle_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    bundle = commands.add_parser("bundle", help="seal or verify a policy bundle directory")
    actions = bundle.add_subparsers(dest="bundle_command", metavar="ACTION", required=True)
    seal = actions.add_parser("seal", help="write manifest.json and print bundle_sha256")
    seal.add_argument("directory", type=Path)
    seal.add_argument(
        "--approval-max-age-seconds", type=int, default=DEFAULT_APPROVAL_MAX_AGE_SECONDS
    )
    seal.set_defaults(run=_seal)
    verify = actions.add_parser("verify", help="load the bundle exactly as the gateway does")
    verify.add_argument("directory", type=Path)
    verify.add_argument("--sha256", required=True, help="expected bundle_sha256 pin")
    verify.set_defaults(run=_verify)
    allowlist = actions.add_parser(
        "allowlist", help="print the verified bundle's tool names, comma-joined (TOOL_ALLOWLIST)"
    )
    allowlist.add_argument("directory", type=Path)
    allowlist.add_argument("--sha256", required=True, help="expected bundle_sha256 pin")
    allowlist.set_defaults(run=_allowlist)
