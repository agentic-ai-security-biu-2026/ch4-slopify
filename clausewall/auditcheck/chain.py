"""Independent verification of the audit chain (docs/CONTRACTS.md section 11).

Written from the contract, not imported from the gateway: a second program that recomputes every
``hash``, ``prev_hash``, ``seq`` and HMAC ``sig`` itself. If anything fails, the log is broken and
nothing in it is trusted.
"""

import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass

from clausewall.canonical import CanonicalJsonError, canonical_json, sha256_json
from clausewall.claim_types import DELIVERED_TO

from .model import LOG_RULE, Entry, Line, Violation, parse_time

GENESIS = "0" * 64
_COMMON = frozenset(
    {
        "seq",
        "ts",
        "clock",
        "event",
        "receipt_id",
        "session_id",
        "principal",
        "tool",
        "args_sha256",
        "resource",
        "decision",
        "policy_ids",
        "clauses",
        "reason",
        "bundle_sha256",
        "prev_hash",
        "hash",
        "sig",
    }
)
_EXTRA: Mapping[str, frozenset[str]] = {
    "bundle": frozenset({"ok"}),
    "decision": frozenset({"request_id"}),
    "result": frozenset({"ok", "result_sha256", "error"}),
    "grant": frozenset({"grant"}),
    "session": frozenset({"ended_session_id"}),
}

# Present only when there is something to say: a P4 decision line names its unbacked claims.
# A decision line of a SQL call Cedar evaluated as another tool names it (CONTRACTS.md 6.1).
# That of an allowed post says where each part of it went (section 5.2).
# That of a call with a config has the config's hash, that of an allowed report its fields; a
# result line has the checker's signed answer (``attestations``).
# A decision line for a tool name outside the catalog logs only its hash and length.
_OPTIONAL: Mapping[str, frozenset[str]] = {
    "decision": frozenset(
        {
            "unbacked_claims",
            "evaluated_as",
            "evaluated_because",
            "tool_sha256",
            "tool_length",
            DELIVERED_TO,
            "config_sha256",
            "report",
        }
    ),
    "result": frozenset({"checker"}),
}


@dataclass(frozen=True)
class Chain:
    entries: tuple[Entry, ...]
    problems: tuple[Violation, ...]


def _parse(raw: bytes) -> Line | str:
    try:
        value = json.loads(raw)
    except ValueError:
        return "not valid JSON"
    if not isinstance(value, dict):
        return "not a JSON object"
    try:
        if canonical_json(value) != raw:
            return "not in canonical JSON form (re-serialized or edited)"
    except CanonicalJsonError as exc:
        return f"not canonical JSON: {exc}"
    extra = _EXTRA.get(str(value.get("event")))
    if extra is None:
        return f"unknown event {value.get('event')!r}"
    required = _COMMON | extra
    if not required <= value.keys() <= required | _OPTIONAL.get(str(value.get("event")), set()):
        return "keys differ from the audit contract"
    return value


def _link(line: Line, seq: int, prev: str, key: bytes) -> list[str]:
    body = {k: v for k, v in line.items() if k not in ("hash", "sig")}
    digest = line.get("hash")
    sig = line.get("sig")
    expected_sig = hmac.new(key, str(digest).encode("ascii", "replace"), hashlib.sha256)
    problems = []
    if line.get("seq") != seq or type(line.get("seq")) is not int:
        problems.append(f"seq is {line.get('seq')!r}, expected {seq} (line missing or reordered)")
    if line.get("prev_hash") != prev:
        problems.append("prev_hash is not the previous line's hash")
    if digest != sha256_json(body):
        problems.append("hash does not match the line (edited)")
    if not isinstance(sig, str) or not hmac.compare_digest(expected_sig.hexdigest(), sig):
        problems.append("bad signature (wrong key or forged line)")
    return problems


def verify_chain(data: bytes, key: bytes) -> Chain:
    """Every line parsed and its link checked; problems are ``log`` violations."""
    *complete, tail = data.split(b"\n")
    entries: list[Entry] = []
    problems: list[Violation] = []
    seq, prev = 0, GENESIS
    for number, raw in enumerate(complete, start=1):
        parsed = _parse(raw)
        if isinstance(parsed, str):
            problems.append(Violation(LOG_RULE, number, parsed))
            continue
        problems.extend(Violation(LOG_RULE, number, m) for m in _link(parsed, seq, prev, key))
        entries.append(Entry(number, parsed, parse_time(parsed.get("ts"))))
        found = parsed.get("seq")
        seq = found + 1 if isinstance(found, int) and not isinstance(found, bool) else seq + 1
        prev = str(parsed.get("hash"))
    if tail:
        problems.append(Violation(LOG_RULE, len(complete) + 1, "partial last line"))
    if not complete and not tail:
        problems.append(Violation(LOG_RULE, 1, "the log is empty"))
    return Chain(tuple(entries), tuple(problems))
