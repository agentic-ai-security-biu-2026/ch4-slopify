"""What the gateway and the witness sign, and how a log is compared with it (pure functions).

- A **checkpoint** (gateway to witness): ``{"type", "log_id", "line_count", "head", "nonce",
  "lines"}``, signed with the gateway's Ed25519 key. ``lines`` are the new audit lines without
  their ``sig``, so the witness recomputes every hash and link itself (``extend``).
- A **statement** (witness to anyone): ``{"type", "log_id", "line_count", "head", "nonce",
  "witnessed_at"}``, signed with the witness's key: at ``witnessed_at`` this was the newest
  checkpoint it held. It answers a checkpoint (the receipt) and ``GET /latest``. The caller draws
  the nonce, so an old statement cannot be replayed as a new answer.

A **record** is ``{"statement", "signature"}`` as one canonical JSON line. The witness's store and
its export are files of records."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from clausewall.canonical import CanonicalJsonError, canonical_json, sha256_json
from clausewall.signed_link import encode_key, is_nonce, signature_problem
from clausewall.signing import sign

CHECKPOINT_TYPE = "clausewall.witness.checkpoint.v1"
STATEMENT_TYPE = "clausewall.witness.statement.v1"
GENESIS = "0" * 64
DEFAULT_LOG_ID = "clausewall"
MAX_LINES = 200  # audit lines in one checkpoint; a longer gap is sent in several
# The public halves of lab/witness/*.pem, whose private halves are published: never real keys.
LAB_PUBLIC_KEYS = frozenset(
    {
        "j0GR4MPuGbWnX0ucJY67E1fJJyZIUaNRr5tMj5jAtzs=",
        "eMQGNYaREcBz1mkHykyfPrXEnfLxO0b4bj0QP2atq4A=",
    }
)
_CHECKPOINT_KEYS = {"type", "log_id", "line_count", "head", "nonce", "lines"}
_STATEMENT_KEYS = {"type", "log_id", "line_count", "head", "nonce", "witnessed_at"}

AuditLine = Mapping[str, object]
Refusal = Literal["malformed", "gap", "backwards", "fork"]


class WitnessError(RuntimeError):
    """The witness did not answer, refused, or its answer does not verify."""


class RefusedError(ValueError):
    """The witness will not sign this checkpoint."""

    def __init__(self, code: Refusal, detail: str) -> None:
        super().__init__(detail)
        self.code = code


@dataclass(frozen=True)
class Checkpoint:
    line_count: int
    head: str  # hash of line ``line_count``; GENESIS for no lines


@dataclass(frozen=True)
class Statement:
    log_id: str
    line_count: int
    head: str
    nonce: str
    witnessed_at: str  # the witness's own clock, UTC

    @property
    def checkpoint(self) -> Checkpoint:
        return Checkpoint(self.line_count, self.head)


NOTHING = Checkpoint(0, GENESIS)


def is_lab_key(public: bytes) -> bool:
    return encode_key(public) in LAB_PUBLIC_KEYS


# --- checkpoints ------------------------------------------------------------------------------


def checkpoint_payload(log_id: str, nonce: str, lines: Sequence[AuditLine]) -> dict[str, object]:
    """The payload for ``lines`` (not empty), each as the log holds it but without ``sig``."""
    last = lines[-1]
    return {
        "type": CHECKPOINT_TYPE,
        "log_id": log_id,
        "line_count": int(str(last["seq"])) + 1,
        "head": last["hash"],
        "nonce": nonce,
        "lines": [{k: v for k, v in line.items() if k != "sig"} for line in lines],
    }


def _chained(lines: Sequence[object]) -> list[tuple[int, str, str]]:
    """``(seq, prev_hash, hash)`` of each line, after recomputing every hash and link."""
    links: list[tuple[int, str, str]] = []
    for line in lines:
        if not isinstance(line, dict):
            raise RefusedError("malformed", "a line is not an object")
        seq, prev, digest = line.get("seq"), line.get("prev_hash"), line.get("hash")
        if type(seq) is not int or seq < 0 or not isinstance(prev, str):
            raise RefusedError("malformed", "a line has no seq or prev_hash")
        try:
            actual = sha256_json({k: v for k, v in line.items() if k != "hash"})
        except (CanonicalJsonError, RecursionError) as exc:
            raise RefusedError("malformed", "a line is not canonical JSON") from exc
        if digest != actual:
            raise RefusedError("malformed", f"line {seq + 1}: hash does not match its content")
        if links and (seq != links[-1][0] + 1 or prev != links[-1][2]):
            raise RefusedError("malformed", f"line {seq + 1} does not follow the line before it")
        links.append((seq, prev, actual))
    return links


def extend(held: Checkpoint, payload: Mapping[str, object]) -> Checkpoint:
    """The new checkpoint if ``payload``'s lines extend ``held``; raises RefusedError.

    The lines may start before the held head (a retry whose receipt was lost): they must then
    pass through it. The held checkpoint itself, sent again, is returned unchanged."""
    lines = payload.get("lines")
    if not isinstance(lines, list) or not 0 < len(lines) <= MAX_LINES:
        raise RefusedError("malformed", f"lines must hold 1 to {MAX_LINES} audit lines")
    links = _chained(lines)
    start, first_prev, _ = links[0]
    made = Checkpoint(links[-1][0] + 1, links[-1][2])
    if (payload.get("line_count"), payload.get("head")) != (made.line_count, made.head):
        raise RefusedError("malformed", "line_count and head are not those of the last line")
    if start > held.line_count:
        raise RefusedError(
            "gap", f"the lines start at {start + 1}; the witness holds {held.line_count}"
        )
    if made.line_count < held.line_count:
        raise RefusedError(
            "backwards",
            f"the log has {made.line_count} lines; the witness signed {held.line_count}",
        )
    passes = first_prev if start == held.line_count else links[held.line_count - start - 1][2]
    if passes != held.head or (start == 0 and first_prev != GENESIS):
        raise RefusedError(
            "fork", f"line {held.line_count} is not the one the witness signed: another history"
        )
    return made


def is_checkpoint(payload: object) -> bool:
    """The keys and types ``extend`` and the service rely on."""
    return (
        isinstance(payload, dict)
        and payload.keys() == _CHECKPOINT_KEYS
        and payload["type"] == CHECKPOINT_TYPE
        and isinstance(payload["log_id"], str)
        and is_nonce(payload["nonce"])
    )


# --- statements -------------------------------------------------------------------------------


def statement_record(key: Ed25519PrivateKey, statement: Statement) -> bytes:
    """The signed statement as one canonical JSON line."""
    payload: dict[str, object] = {
        "type": STATEMENT_TYPE,
        "log_id": statement.log_id,
        "line_count": statement.line_count,
        "head": statement.head,
        "nonce": statement.nonce,
        "witnessed_at": statement.witnessed_at,
    }
    return canonical_json({"statement": payload, "signature": sign(key, payload)}) + b"\n"


def read_record(raw: bytes, public: bytes) -> Statement:
    """One signed statement; raises WitnessError unless it is well formed and verifies."""
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise WitnessError("not a signed statement (not JSON)") from exc
    if not isinstance(record, dict) or record.keys() != {"statement", "signature"}:
        raise WitnessError("not a signed statement")
    body = record["statement"]
    if not isinstance(body, dict) or body.keys() != _STATEMENT_KEYS:
        raise WitnessError("not a witness statement of this version")
    count = body["line_count"]
    texts = [body[k] for k in ("log_id", "head", "nonce", "witnessed_at")]
    if body["type"] != STATEMENT_TYPE or type(count) is not int or count < 0:
        raise WitnessError("not a witness statement of this version")
    if not all(isinstance(text, str) for text in texts):
        raise WitnessError("not a witness statement of this version")
    problem = signature_problem(public, "witness", body, record["signature"])
    if problem is not None:
        raise WitnessError(f"forged statement or wrong witness key: {problem}")
    return Statement(texts[0], count, texts[1], texts[2], texts[3])


def read_records(data: bytes, public: bytes, log_id: str) -> tuple[Statement, ...]:
    """Every statement of an export or an answer, all about ``log_id``; raises WitnessError."""
    *lines, tail = data.split(b"\n")
    if tail or not lines:
        raise WitnessError("the witness file is empty or its last line is cut")
    found = []
    for number, raw in enumerate(lines, start=1):
        try:
            statement = read_record(raw, public)
        except WitnessError as exc:
            raise WitnessError(f"witness line {number}: {exc}") from exc
        if statement.log_id != log_id:
            raise WitnessError(f"witness line {number}: about another log, {statement.log_id!r}")
        found.append(statement)
    return tuple(found)


def rolled_back(statements: Sequence[Statement], heads: Sequence[str]) -> str | None:
    """Why the log (``heads[i]`` = hash of line i+1) is not the one the witness signed, or None."""
    newest = max(statements, key=lambda s: s.line_count)
    if newest.line_count > len(heads):
        return (
            f"the log has {len(heads)} lines; the witness signed {newest.line_count} "
            f"({newest.witnessed_at}): the log was rolled back or deleted"
        )
    for statement in sorted(statements, key=lambda s: s.line_count):
        count = statement.line_count
        if (heads[count - 1] if count else GENESIS) != statement.head:
            return (
                f"line {count} is not the line the witness signed ({statement.witnessed_at}): "
                "the log was replaced by another history"
            )
    return None
