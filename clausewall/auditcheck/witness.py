"""Independent check of a log against its separate witness (docs/CONTRACTS.md section 11, R7).

Written from the contract, not imported from the gateway or ``clausewall.witness``. A witness
record is one canonical JSON line ``{"statement": {"type": "clausewall.witness.statement.v1",
"log_id", "line_count", "head", "nonce", "witnessed_at"}, "signature": {"alg", "key_id",
"value"}}``, signed with the witness's Ed25519 key over the canonical JSON of the statement.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass

from clausewall.canonical import CanonicalJsonError, canonical_json

from .ed25519 import PinnedKeys, verify
from .model import LOG_RULE, Violation

_TYPE = "clausewall.witness.statement.v1"
_KEYS = frozenset({"type", "log_id", "line_count", "head", "nonce", "witnessed_at"})
_GENESIS = "0" * 64
_Signed = tuple[int, str, str]  # line count, head, time


@dataclass(frozen=True)
class WitnessEvidence:
    """What the witness answered, or a file exported from it, and what it must match."""

    data: bytes
    public_key: bytes  # pinned by the reader of the log, never taken from the data
    log_id: str
    nonce: str | None = None  # of the live request; None for a file


@dataclass(frozen=True)
class Witnessed:
    newest: int  # the newest line count the witness signed
    at: str
    problems: tuple[Violation, ...]


def _record(raw: bytes, evidence: WitnessEvidence) -> _Signed | str:
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or canonical_json(value) != raw:
            return "not a canonical JSON object"
    except (ValueError, RecursionError, CanonicalJsonError):
        return "not a canonical JSON object"
    body = value.get("statement")
    if not isinstance(body, dict) or body.keys() != _KEYS or body["type"] != _TYPE:
        return "not a witness statement of version 1"
    count, head, at = body["line_count"], body["head"], body["witnessed_at"]
    if type(count) is not int or count < 0 or not isinstance(head, str) or not isinstance(at, str):
        return "line_count/head/witnessed_at have the wrong type"
    keys = PinnedKeys(False, {"witness": evidence.public_key})
    problem = verify(keys, "witness", body, value.get("signature"))
    if problem is not None:
        return f"not signed by the pinned witness key ({problem})"
    if body["log_id"] != evidence.log_id:
        return "a statement about another log"
    if evidence.nonce is not None and body["nonce"] != evidence.nonce:
        return "an old answer, not one to this request (replayed)"
    return count, head, at


def _against(records: Sequence[_Signed], heads: Sequence[str]) -> list[Violation]:
    count, _, at = max(records)
    if count == 0:
        return [Violation(LOG_RULE, 1, "the witness has no checkpoint of this log")]
    if count > len(heads):
        detail = (
            f"the log has {len(heads)} lines; the witness signed {count} ({at}): the log was "
            "rolled back or deleted"
        )
        return [Violation(LOG_RULE, max(len(heads), 1), detail)]
    for count, head, at in sorted(records):
        if (heads[count - 1] if count else _GENESIS) != head:
            detail = f"line {count} is not the line the witness signed ({at}): the log was replaced"
            return [Violation(LOG_RULE, max(count, 1), detail)]
    return []


def check_witness(evidence: WitnessEvidence, heads: Sequence[str]) -> Witnessed:
    """Every record must verify and agree with the log (``heads[i]`` = hash of line i+1)."""
    *complete, tail = evidence.data.split(b"\n")
    problems: list[Violation] = []
    records: list[_Signed] = []
    for number, raw in enumerate(complete, start=1):
        parsed = _record(raw, evidence)
        if isinstance(parsed, str):
            problems.append(Violation(LOG_RULE, 1, f"witness line {number}: {parsed}"))
        else:
            records.append(parsed)
    if tail or not complete:
        problems.append(Violation(LOG_RULE, 1, "the witness data is empty or cut"))
    if records:
        problems.extend(_against(records, heads))
    count, _, at = max(records, default=(0, "", ""))
    return Witnessed(count, at, tuple(problems))
