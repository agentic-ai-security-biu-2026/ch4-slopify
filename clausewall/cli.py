"""Command-line entry point: `clausewall <command> [options]`."""

import argparse
from collections.abc import Callable, Sequence

from clausewall import __version__
from clausewall.cli_audit import add_audit_commands
from clausewall.cli_bundle import add_bundle_commands
from clausewall.cli_grants import add_grant_commands
from clausewall.compiler.cli import add_compiler_commands
from clausewall.suggest.cli import add_suggest_command


def build_parser() -> argparse.ArgumentParser:
    """Each subcommand is registered as `commands.add_parser(...).set_defaults(run=handler)`."""
    parser = argparse.ArgumentParser(prog="clausewall", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    add_bundle_commands(commands)
    add_audit_commands(commands)
    add_grant_commands(commands)
    add_compiler_commands(commands)
    add_suggest_command(commands)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    run: Callable[[argparse.Namespace], int] = args.run  # set by every subcommand's parser
    return run(args)
