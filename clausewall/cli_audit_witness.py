"""The audit commands' ``--witness`` option: which witness, with which pinned key (R7).

Default: the gateway's own witness (``CLAUSEWALL_WITNESS_URL``) when the log is the gateway's own
``CLAUSEWALL_AUDIT_PATH``. ``--witness`` takes a URL or a file exported from the witness. A live
answer is fresh (it signs this request's nonce); a file is only as new as its last statement."""

import argparse
import os
from dataclasses import dataclass
from pathlib import Path

from clausewall.auditcheck.witness import WitnessEvidence
from clausewall.signed_link import decode_key, new_nonce
from clausewall.witness.client import fetch_latest
from clausewall.witness.protocol import (
    DEFAULT_LOG_ID,
    Statement,
    WitnessError,
    is_lab_key,
    read_records,
    rolled_back,
)

URL_ENV = "CLAUSEWALL_WITNESS_URL"
KEY_ENV = "CLAUSEWALL_WITNESS_PUBKEY"
LOG_ID_ENV = "CLAUSEWALL_WITNESS_LOG_ID"
NO_WITNESS = (
    "!!! NO WITNESS: this log was not compared with a separate witness, so a log rolled back "
    "together with its anchors looks exactly like this one (R7). Pass --witness URL|FILE"
)


@dataclass(frozen=True)
class WitnessChoice:
    source: str  # a URL or a file
    public_key: bytes
    log_id: str

    @property
    def live(self) -> bool:
        return self.source.startswith(("http://", "https://"))


def add_witness_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--witness",
        metavar="URL|FILE",
        help="the audit witness, or a file exported from it: refuse a log that lacks anything "
        f"it signed (default: ${URL_ENV} for the gateway's own log)",
    )
    group.add_argument("--no-witness", action="store_true", help="do not ask the witness")
    parser.add_argument(
        "--witness-key", metavar="BASE64", help=f"its pinned public key (default: ${KEY_ENV})"
    )
    parser.add_argument(
        "--witness-log", metavar="ID", help=f"the log's id there (default: ${LOG_ID_ENV})"
    )


def choose_witness(args: argparse.Namespace, own_log: bool) -> WitnessChoice | None:
    """The witness to use, or None; raises WitnessError when it has no usable pinned key."""
    source = args.witness or (os.environ.get(URL_ENV) if own_log else None)
    if args.no_witness or not source:
        return None
    key = args.witness_key or os.environ.get(KEY_ENV, "")
    if not key:
        raise WitnessError(f"no pinned witness key: pass --witness-key or set {KEY_ENV}")
    try:
        public = decode_key(key)
    except ValueError as exc:
        raise WitnessError(f"the pinned witness key is {exc}") from exc
    log_id = args.witness_log or os.environ.get(LOG_ID_ENV) or DEFAULT_LOG_ID
    return WitnessChoice(source, public, log_id)


def obtain(choice: WitnessChoice) -> WitnessEvidence:
    """The witness's signed data, not yet checked. Read it before the log, so that a checkpoint
    made meanwhile never covers lines not yet read."""
    if choice.live:
        nonce = new_nonce()
        data = fetch_latest(choice.source, choice.log_id, nonce)
        return WitnessEvidence(data, choice.public_key, choice.log_id, nonce)
    try:
        data = Path(choice.source).read_bytes()
    except OSError as exc:
        raise WitnessError(f"witness file unreadable: {exc}") from exc
    return WitnessEvidence(data, choice.public_key, choice.log_id)


def confirm(evidence: WitnessEvidence, heads: list[str]) -> Statement:
    """The newest statement, if the log holds everything the witness signed; else WitnessError."""
    statements = read_records(evidence.data, evidence.public_key, evidence.log_id)
    if evidence.nonce is not None and any(s.nonce != evidence.nonce for s in statements):
        raise WitnessError("the witness's answer is not to this request (replayed)")
    newest = max(statements, key=lambda s: (s.line_count, s.witnessed_at))
    if newest.line_count == 0:
        raise WitnessError(f"the witness has no checkpoint of log {evidence.log_id!r}")
    problem = rolled_back(statements, heads)
    if problem is not None:
        raise WitnessError(problem)
    return newest


def describe(choice: WitnessChoice, newest: Statement, lines: int) -> str:
    """One line for a log that agrees with its witness, with what that leaves open."""
    after = lines - newest.line_count
    rest = f"; the {after} line(s) after it are not witnessed yet" if after else ""
    lab = " [LAB KEY: anyone can forge this]" if is_lab_key(choice.public_key) else ""
    return (
        f"witness: {choice.source} signed line {newest.line_count} of {lines}, "
        f"as of {newest.witnessed_at}{rest}{lab}"
    )
