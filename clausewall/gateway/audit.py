"""Tamper-evident audit log (docs/CONTRACTS.md section 11).

Append-only JSONL: each line is ``canonical_json(line)`` and carries ``prev_hash`` (the previous
line's ``hash``), ``hash = sha256_json(line without hash and sig)`` and
``sig = HMAC-SHA256(key, hash)``. Lines are built by the pure ``*_line`` functions, chained by
``seal`` and written durably by ``AuditLog``; ``scan_log`` checks a file offline.
"""

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal, cast

from clausewall.canonical import CanonicalJsonError, canonical_json, sha256_json
from clausewall.gateway import anchor as anchors
from clausewall.gateway.engine import Decision
from clausewall.gateway.witnessing import NOT_WITNESSED, WitnessedLog, WitnessPort
from clausewall.witness.protocol import WitnessError

AuditLine = dict[str, object]
Clock = Literal["real", "simulated"]

GENESIS = "0" * 64
CHAIN_KEYS = frozenset({"seq", "prev_hash", "hash", "sig"})
COMMON_KEYS = CHAIN_KEYS | frozenset(
    {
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
    }
)
EXTRA_KEYS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "bundle": frozenset({"ok"}),
        "decision": frozenset({"request_id"}),
        "result": frozenset({"ok", "result_sha256", "error"}),
        "grant": frozenset({"grant"}),
        "session": frozenset({"ended_session_id"}),
    }
)
# Keys a line of that event may carry, only when it has something to say (CONTRACTS.md 11): a
# decision line refused under P4 names the claims that lacked evidence; a decision line of a SQL
# call evaluated as another tool names that tool (CONTRACTS.md 6.1); that of an allowed post says
# where it went (5.2), and of an allowed report what it says and cites; that of a call with a config
# has the config's hash. A result line has the checker's answer (R10). Absent everywhere else,
# so every other line, and every log written before the key existed, is byte for byte unchanged.
OPTIONAL_KEYS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "decision": frozenset(
            {
                "unbacked_claims",
                "evaluated_as",
                "evaluated_because",
                "tool_sha256",
                "tool_length",
                "delivered_to",
                "config_sha256",
                "report",
            }
        ),
        "result": frozenset({"checker"}),
    }
)
_SIGNED_OUT = frozenset({"hash", "sig"})
# Set to 1 for one start to accept a non-empty log that has no anchor file (one written before
# anchors existed, or whose anchor file was lost): the gateway logs a warning and anchors it as
# it is. Anything already cut from it before then cannot be detected. ``clausewall audit adopt``
# does the same offline, without the environment variable staying set.
ADOPT_ENV = "CLAUSEWALL_AUDIT_ADOPT_UNANCHORED"
# The gateway refuses to start on a missing or empty log with no anchors unless the operator
# declares a first start: ``python -m clausewall.gateway --init-audit`` or this set to 1
# (residual R7). Deleting both files needs no key, and would otherwise restart
# the gateway on a fresh genesis anchor with the history gone and nothing said.
INIT_ENV = "CLAUSEWALL_AUDIT_INIT"
_LOG = logging.getLogger("clausewall.audit")


class AuditError(RuntimeError):
    """The audit log cannot be opened, verified or written. The gateway must not proceed."""


@dataclass(frozen=True)
class Stamp:
    """Fields every line takes from the request: its clock reading and the loaded bundle."""

    ts: str  # YYYY-MM-DDTHH:MM:SSZ (section 4)
    clock: Clock
    bundle_sha256: str | None  # None until a manifest has been read


@dataclass(frozen=True)
class Problem:
    """One verification failure; ``line`` is 1-based."""

    line: int
    message: str

    def __str__(self) -> str:
        return f"line {self.line}: {self.message}"


@dataclass(frozen=True)
class ChainScan:
    """Result of reading a log: the well-formed lines, the last hash and every problem found."""

    lines: tuple[AuditLine, ...]
    head: str
    problems: tuple[Problem, ...]


def new_receipt_id() -> str:
    """``"r-" + 16 random hex``, shared by a decision line and its result/grant line."""
    return "r-" + secrets.token_hex(8)


# --- line construction (pure) -----------------------------------------------------------------


def _event(event: str, stamp: Stamp, fields: Mapping[str, object]) -> AuditLine:
    blank = dict.fromkeys(COMMON_KEYS - CHAIN_KEYS)
    return {
        **blank,
        "event": event,
        "ts": stamp.ts,
        "clock": stamp.clock,
        "bundle_sha256": stamp.bundle_sha256,
        **fields,
    }


def bundle_line(stamp: Stamp, *, ok: bool, reason: str | None) -> AuditLine:
    """Gateway start: the bundle load result (``reason`` on failure)."""
    return _event("bundle", stamp, {"ok": ok, "reason": reason})


def decision_line(
    stamp: Stamp,
    *,
    receipt_id: str,
    principal: str | None,
    session_id: str | None,
    tool: str | None,
    args_sha256: str | None,
    resource: str | None,
    decision: Decision,
    request_id: str | None,
    unbacked_claims: Sequence[Mapping[str, object]] = (),
    evaluated_as: str | None = None,
    evaluated_because: str | None = None,
    tool_sha256: str | None = None,
    tool_length: int | None = None,
    delivered_to: Mapping[str, str] | None = None,
    config_sha256: str | None = None,
    report: Mapping[str, str] | None = None,
) -> AuditLine:
    """Every POST, before any side effect. Pre-Cedar denies carry empty policy_ids/clauses.
    Added only when given: ``unbacked_claims`` (a P4 denial's claim ids and fixed texts),
    ``evaluated_as`` and ``evaluated_because`` (what Cedar evaluated a SQL call as, and the SQL
    keywords that decided it), ``delivered_to`` (where an allowed post goes, section 5.2),
    ``config_sha256`` (of the call's config), ``report`` (an allowed report's verified fields)."""
    unbacked = {"unbacked_claims": [dict(d) for d in unbacked_claims]} if unbacked_claims else {}
    evaluated: dict[str, str] = {} if evaluated_as is None else {"evaluated_as": evaluated_as}
    if evaluated_as is not None and evaluated_because is not None:
        evaluated["evaluated_because"] = evaluated_because
    # a tool name outside the catalog: only its hash and length (``tool`` is None)
    hashed: dict[str, object] = {"tool_sha256": tool_sha256, "tool_length": tool_length}
    unknown = {} if tool_sha256 is None else hashed
    delivered = {} if delivered_to is None else {"delivered_to": dict(delivered_to)}
    return _event(
        "decision",
        stamp,
        {
            "receipt_id": receipt_id,
            "principal": principal,
            "session_id": session_id,
            "tool": tool,
            "args_sha256": args_sha256,
            "resource": resource,
            "decision": decision.outcome,
            "reason": decision.reason,
            "policy_ids": list(decision.policy_ids),
            "clauses": list(decision.clauses),
            "request_id": request_id,
            **unbacked,
            **evaluated,
            **unknown,
            **delivered,
            **({} if config_sha256 is None else {"config_sha256": config_sha256}),
            **({} if report is None else {"report": dict(report)}),
        },
    )


def _allowed(decided: Mapping[str, object]) -> Mapping[str, object]:
    if decided.get("event") != "decision" or decided.get("decision") != "allow":
        raise AuditError("a result/grant line must follow an allow decision line")
    return decided


def result_line(
    stamp: Stamp,
    *,
    decided: Mapping[str, object],
    ok: bool,
    result_sha256: str | None,
    error: str | None,
    checker: Mapping[str, object] | None = None,
) -> AuditLine:
    """After the backend call; identity fields are copied from the allow line ``decided``.
    ``checker``: the checker's signed answer about it, or why there is none (``attesting``)."""
    source = _allowed(decided)
    copied = ("receipt_id", "session_id", "principal", "tool", "args_sha256", "resource")
    return _event(
        "result",
        stamp,
        {
            **{name: source[name] for name in copied},
            "ok": ok,
            "result_sha256": result_sha256,
            "error": error,
            **({} if checker is None else {"checker": dict(checker)}),
        },
    )


def _grant_line(stamp: Stamp, decided: Mapping[str, object], grant: AuditLine) -> AuditLine:
    source = _allowed(decided)
    copied = ("receipt_id", "principal", "tool")
    return _event("grant", stamp, {**{name: source[name] for name in copied}, "grant": grant})


def approval_grant_line(
    stamp: Stamp,
    *,
    decided: Mapping[str, object],
    request_id: str,
    approver: str,
    issued_at: str,
    tool: str,
    resource: str,
    args_sha256: str,
    evaluated_as: str | None = None,
    evaluated_because: str | None = None,
) -> AuditLine:
    """After an allowed ``POST /approvals``. ``tool``, ``resource`` and ``args_sha256`` are those
    of the held request that was approved (the line's own ``tool`` is ``approve``), and for a SQL
    call evaluated as another tool, ``evaluated_as`` and ``evaluated_because`` (CONTRACTS.md 6.1):
    what the approver was shown it is."""
    evaluated: AuditLine = {}
    if evaluated_as is not None:
        evaluated["evaluated_as"] = evaluated_as
        if evaluated_because is not None:
            evaluated["evaluated_because"] = evaluated_because
    grant: AuditLine = {
        "type": "approval",
        "request_id": request_id,
        "approver": approver,
        "issued_at": issued_at,
        "tool": tool,
        "resource": resource,
        "args_sha256": args_sha256,
        **evaluated,
    }
    return _grant_line(stamp, decided, grant)


def elevation_grant_line(
    stamp: Stamp, *, decided: Mapping[str, object], agent: str, session_id: str, granted_at: str
) -> AuditLine:
    """After an allowed ``POST /elevations``; ``session_id`` is the agent's current session."""
    grant: AuditLine = {
        "type": "elevation",
        "agent": agent,
        "session_id": session_id,
        "granted_at": granted_at,
    }
    return _grant_line(stamp, decided, grant)


def session_line(
    stamp: Stamp,
    *,
    receipt_id: str,
    principal: str,
    session_id: str,
    ended_session_id: str | None,
) -> AuditLine:
    """After ``POST /sessions``: the new session and the one it ended, if any."""
    return _event(
        "session",
        stamp,
        {
            "receipt_id": receipt_id,
            "principal": principal,
            "session_id": session_id,
            "ended_session_id": ended_session_id,
        },
    )


# --- chaining and verification (pure) ---------------------------------------------------------


def _key_bytes(key: str) -> bytes:
    if not key:
        raise AuditError("empty audit key refused (CLAUSEWALL_RECEIPT_KEY)")
    return key.encode("utf-8")


def _sign(digest: str, key: bytes) -> str:
    return hmac.new(key, digest.encode("utf-8"), hashlib.sha256).hexdigest()


def _unsigned(line: Mapping[str, object]) -> AuditLine:
    return {name: value for name, value in line.items() if name not in _SIGNED_OUT}


def seal(line_without_hash: Mapping[str, object], prev_hash: str, key: str) -> AuditLine:
    """Return the line with ``prev_hash``, ``hash`` and ``sig`` set. ``seq`` must already be set."""
    body = {**_unsigned(line_without_hash), "prev_hash": prev_hash}
    digest = sha256_json(body)
    return {**body, "hash": digest, "sig": _sign(digest, _key_bytes(key))}


def _shape_problem(line: Mapping[str, object]) -> str | None:
    extra = EXTRA_KEYS.get(str(line.get("event")))
    if extra is None:
        return f"unknown event {line.get('event')!r}"
    expected = COMMON_KEYS | extra
    allowed = expected | OPTIONAL_KEYS.get(str(line.get("event")), frozenset())
    if not expected <= line.keys() <= allowed:
        missing, unexpected = sorted(expected - line.keys()), sorted(line.keys() - allowed)
        return f"keys differ from the contract: missing {missing}, unexpected {unexpected}"
    chain_types_ok = type(line["seq"]) is int and all(
        isinstance(line[name], str) for name in ("prev_hash", "hash", "sig")
    )
    return None if chain_types_ok else "seq/prev_hash/hash/sig have the wrong type"


def _parse(raw: bytes) -> AuditLine | str:
    """The line as a dict, or a description of why it is not a well-formed audit line."""
    try:
        line = json.loads(raw)
    except ValueError:
        return "not valid JSON (garbage or partial line)"
    if not isinstance(line, dict):
        return "not a JSON object"
    try:
        canonical = canonical_json(line)
    except CanonicalJsonError as exc:
        return f"not canonical JSON: {exc}"
    if canonical != raw:
        return "not canonical JSON encoding (line re-serialized or edited)"
    return _shape_problem(line) or line


def _link_problems(line: AuditLine, seq: int, prev_hash: str, key: bytes) -> tuple[str, ...]:
    digest = str(line["hash"])
    checks = (
        (line["seq"] == seq, f"seq is {line['seq']}, expected {seq} (line missing or reordered)"),
        (line["prev_hash"] == prev_hash, "prev_hash does not match the previous line's hash"),
        (digest == sha256_json(_unsigned(line)), "hash does not match the line content (edited)"),
        (
            hmac.compare_digest(_sign(digest, key).encode(), str(line["sig"]).encode()),
            "bad signature (wrong key or forged line)",
        ),
    )
    return tuple(message for ok, message in checks if not ok)


def _scan(data: bytes, key: bytes) -> ChainScan:
    *complete, tail = data.split(b"\n")
    lines: list[AuditLine] = []
    problems: list[Problem] = []
    seq, head = 0, GENESIS
    for number, raw in enumerate(complete, start=1):
        parsed = _parse(raw)
        if isinstance(parsed, str):
            problems.append(Problem(number, parsed))
            continue
        problems.extend(Problem(number, m) for m in _link_problems(parsed, seq, head, key))
        lines.append(parsed)
        seq, head = cast(int, parsed["seq"]) + 1, str(parsed["hash"])
    if tail:
        problems.append(Problem(len(complete) + 1, "partial last line (no trailing newline)"))
    return ChainScan(tuple(lines), head, tuple(problems))


def scan_log(path: Path, key: str) -> ChainScan:
    """Read and verify ``path``; raises AuditError only if it cannot be read or the key is empty.

    No ``problems`` means the chain verifies under ``key``. Detected: an edited field (hash), a
    forged or re-hashed line or the wrong key (sig), a deleted, inserted or reordered line (seq
    and prev_hash), a non-canonical encoding, keys that differ from the contract, garbage lines
    and a partial last line.

    Not detectable from the file alone: removing the last N complete lines (or emptying the
    file) leaves a shorter chain that still verifies, and anyone holding the key can rewrite the
    whole log. ``AuditLog`` therefore checkpoints its head to an anchor file (``anchor.py``) and
    refuses to open a log behind it, or a non-empty log without one; ``clausewall audit verify``
    checks the anchor file beside the log by default, or a copy kept elsewhere (``--anchor``).
    """
    key_bytes = _key_bytes(key)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise AuditError(f"cannot read audit log {path}: {exc}") from exc
    return _scan(data, key_bytes)


# --- durable writer ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Tip:
    seq: int  # seq of the next line
    head: str  # hash of the last line on disk
    size: int  # file size in bytes after the last line


def _roll_back(path: Path, size: int) -> str | None:
    """Truncate a failed append away; return why that failed, or None."""
    try:
        os.truncate(path, size)
    except OSError as exc:
        return f"rollback to {size} bytes failed: {exc}"
    return None


def is_commitment(line: Mapping[str, object]) -> bool:
    """An allow decision (its side effect runs next) or a grant: anchored as soon as written."""
    return line.get("event") == "grant" or (
        line.get("event") == "decision" and line.get("decision") == "allow"
    )


@dataclass(frozen=True)
class Anchoring:
    """Where and when the writer checkpoints its head (``anchor.py``, residual R7).

    ``path`` None: ``<log>.anchors`` beside the log. A checkpoint is written at open (of an
    empty log: a genesis anchor at 0 lines, so the anchor file exists from the start; else when
    the log has lines the newest anchor does not cover), after every line ``after`` selects,
    after ``every`` lines without one, and by ``checkpoint()`` (at shutdown).

    A non-empty log with no anchors (file missing or empty) is refused: deleting the anchor
    file would otherwise let a cut log restart. ``adopt_unanchored`` (or ``ADOPT_ENV=1``)
    accepts it once, with a warning, and anchors it as it is."""

    path: Path | None = None
    every: int = 32
    after: Callable[[Mapping[str, object]], bool] = is_commitment
    adopt_unanchored: bool = False


DEFAULT_ANCHORING = Anchoring()


def _adopting(anchoring: Anchoring) -> bool:
    return anchoring.adopt_unanchored or os.environ.get(ADOPT_ENV, "") == "1"


def _empty_or_missing(path: Path) -> bool:
    """True when ``path`` does not exist or has no bytes; raises AuditError if it cannot be read."""
    try:
        return path.stat().st_size == 0
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise AuditError(f"cannot read {path}: {exc}") from exc


def first_start(log_path: Path, anchor_path: Path | None, *, init: bool) -> bool:
    """Whether opening ``log_path`` would start a new history (log and anchors both missing or
    empty). Raises AuditError when it would and the operator did not declare it (``init``):
    deleting both files needs no key, and must not restart the gateway on a fresh genesis
    anchor in silence. With ``init`` the caller must say loudly that it started a new log.
    A log or anchor file that has content is never a first start, whatever ``init`` says;
    the usual checks (chain, anchors, adoption) then apply."""
    anchor_file = anchor_path or anchors.default_anchor_path(log_path)
    fresh = _empty_or_missing(log_path) and _empty_or_missing(anchor_file)
    if fresh and not init:
        raise AuditError(
            f"no audit history: {log_path} and its anchors {anchor_file} are both missing or "
            "empty. That is a first start, or the log and its anchors were deleted together "
            "(which needs no key). If this is a deliberate first start, say so: "
            f"--init-audit or {INIT_ENV}=1. Otherwise restore both files, or check the log "
            "against a copy of its anchors kept elsewhere (`clausewall audit verify --anchor`)"
        )
    return fresh


class AuditLog:
    """The single writer of one audit file. Thread-safe; every append is fsynced before return.

    Opening verifies the whole existing chain and raises AuditError if anything is wrong,
    including a log *behind its anchors* (shorter than, or different from, what an anchor
    records: residual R7). A failed append is truncated away so the file and the in-memory tip
    stay identical; if even that fails, or an anchor cannot be written, the log refuses every
    later append (fail closed). ``anchoring=None`` turns checkpoints off.

    With a ``witness`` the log must also hold everything the witness signed, or it is not opened,
    and no commitment (``is_commitment``) returns before the witness's receipt for it. Without a
    receipt the append raises; the witness is asked again at the next one.
    """

    def __init__(
        self,
        path: Path,
        key: str,
        anchoring: Anchoring | None = DEFAULT_ANCHORING,
        witness: WitnessPort | None = None,
    ) -> None:
        self._path = path
        self._key = key
        self._lock = threading.Lock()
        self._failure: str | None = None
        _key_bytes(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(exist_ok=True)
        except OSError as exc:
            raise AuditError(f"cannot create audit log {path}: {exc}") from exc
        scan = scan_log(path, key)
        if scan.problems:
            shown = "; ".join(str(problem) for problem in scan.problems[:3])
            raise AuditError(f"audit chain {path} does not verify ({shown})")
        sizes = [len(canonical_json(line)) + 1 for line in scan.lines]
        self._tip = _Tip(len(scan.lines), scan.head, sum(sizes))
        last_bundle = scan.lines[-1].get("bundle_sha256") if scan.lines else None
        self._bundle = last_bundle if isinstance(last_bundle, str) else None
        self._anchoring = anchoring
        self._anchor_path = (
            None if anchoring is None else anchoring.path or anchors.default_anchor_path(path)
        )
        self._anchored: anchors.Anchor | None = None
        if anchoring is not None and self._anchor_path is not None:
            self._anchored = self._check_anchors(scan, _adopting(anchoring))
        self._witnessed = None if witness is None else WitnessedLog(path, witness)
        if self._witnessed is not None:
            self._check_witness(self._witnessed, scan, sizes)
        if self._anchor_path is not None and (self._anchored is None or self._unanchored()):
            with self._lock:
                self._anchor()

    @property
    def anchor_path(self) -> Path | None:
        return self._anchor_path

    def latest_anchor(self) -> anchors.Anchor | None:
        """The newest checkpoint written or verified, for an operator to record elsewhere."""
        with self._lock:
            return self._anchored

    def checkpoint(self) -> anchors.Anchor | None:
        """Anchor and witness the current head now (at shutdown); None when anchoring is off."""
        with self._lock:
            if self._failure is not None:
                raise AuditError(f"audit log disabled after a failed write: {self._failure}")
            if self._anchor_path is not None and self._unanchored():
                self._anchor()
            if self._witnessed is not None:
                self._get_receipt(self._witnessed)
            return self._anchored

    def _check_witness(self, witnessed: WitnessedLog, scan: ChainScan, sizes: list[int]) -> None:
        """At open: refuse a log the witness has seen more of, then send it the rest."""
        try:
            witnessed.resume([str(line["hash"]) for line in scan.lines], sizes)
        except WitnessError as exc:
            raise AuditError(f"audit log {self._path} against its witness: {exc}") from exc
        self._get_receipt(witnessed)

    def _get_receipt(self, witnessed: WitnessedLog) -> None:
        """The witness's receipt for every line on disk, or AuditError."""
        try:
            witnessed.catch_up(self._tip.size)
        except WitnessError as exc:
            raise AuditError(f"no receipt from the audit witness: {exc}") from exc

    def _witness(self, line: AuditLine) -> None:
        """A commitment needs its receipt now. Other lines are sent with the next one, or once
        ``every`` of them have gathered; failing then is only a warning, as nothing runs on them."""
        witnessed = self._witnessed
        if witnessed is None:
            return
        commitment = is_commitment(line)
        every = DEFAULT_ANCHORING.every if self._anchoring is None else self._anchoring.every
        if not commitment and (self._tip.seq - witnessed.count) % max(every, 1):
            return
        try:
            self._get_receipt(witnessed)
        except AuditError as exc:
            if not commitment:
                _LOG.warning("%s", exc)
                return
            self._record_not_run(line)
            raise

    def _record_not_run(self, line: AuditLine) -> None:
        """An allowed tool call that got no receipt is refused: say in the log it never ran."""
        if line.get("event") != "decision" or line.get("request_id") is None:
            return
        clock = cast(Clock, line["clock"])
        stamp = Stamp(str(line["ts"]), clock, cast("str | None", line["bundle_sha256"]))
        self._put(
            result_line(stamp, decided=line, ok=False, result_sha256=None, error=NOT_WITNESSED)
        )

    def _unanchored(self) -> bool:
        """Lines on disk that no anchor covers yet."""
        return self._tip.seq > (0 if self._anchored is None else self._anchored.line_count)

    def _check_anchors(self, scan: ChainScan, adopt: bool) -> anchors.Anchor | None:
        if self._anchor_path is None:
            raise AuditError("internal: anchors checked with anchoring off")
        try:
            found = anchors.read_anchors(self._anchor_path, _key_bytes(self._key), required=False)
        except OSError as exc:
            raise AuditError(f"cannot read audit anchors {self._anchor_path}: {exc}") from exc
        heads = [str(line["hash"]) for line in scan.lines]
        problems = (*found.problems, *anchors.behind(found.anchors, heads))
        if problems:
            shown = "; ".join(problems[:3])
            raise AuditError(
                f"audit log {self._path} is behind its anchors {self._anchor_path} ({shown})"
            )
        if heads and not found.anchors:
            self._unanchored_log(len(heads), adopt)
        return found.newest

    def _unanchored_log(self, lines: int, adopt: bool) -> None:
        """A non-empty log without anchors: refuse it, or adopt it as it is (with a warning)."""
        if not adopt:
            raise AuditError(
                f"audit log {self._path} has {lines} lines but no anchors in "
                f"{self._anchor_path} (deleted or emptied?): a log cut together with its "
                "anchor file would look the same, so it is not trusted on first use. If this "
                "log predates anchors or its anchor file was lost, adopt it as it is: "
                f"`clausewall audit adopt {self._path}` or {ADOPT_ENV}=1 for one start"
            )
        _LOG.warning(
            "ADOPTED unanchored audit log %s (%d lines) as it is (%s): anything removed from "
            "it before now cannot be detected; first anchor written to %s",
            self._path, lines, ADOPT_ENV, self._anchor_path,
        )  # fmt: skip

    def _anchor(self) -> None:
        """Write a checkpoint of the tip; on failure disable the log (lock held)."""
        if self._anchor_path is None:
            raise AuditError("internal: anchor written with anchoring off")
        tip = self._tip
        made = anchors.Anchor(tip.seq, tip.head, anchors.now_text(), self._bundle)
        try:
            anchors.append_anchor(self._anchor_path, made, _key_bytes(self._key))
        except OSError as exc:
            self._failure = f"anchor write failed: {exc}"
            raise AuditError(f"audit anchor write failed: {exc}; log disabled") from exc
        self._anchored = made

    def _due(self, line: AuditLine) -> bool:
        anchoring = self._anchoring
        if anchoring is None or self._anchor_path is None:
            return False
        done = 0 if self._anchored is None else self._anchored.line_count
        return anchoring.after(line) or self._tip.seq - done >= max(anchoring.every, 1)

    def append(self, event: Mapping[str, object]) -> AuditLine:
        """Assign seq and prev_hash, write one line durably and return it, or raise AuditError.
        A line that is due an anchor is anchored, and a commitment witnessed, before this
        returns (so before the side effect of an allowed call)."""
        with self._lock:
            if self._failure is not None:
                raise AuditError(f"audit log disabled after a failed write: {self._failure}")
            line = self._put(event)
            if self._due(line):
                self._anchor()
            self._witness(line)
            return line

    def _put(self, event: Mapping[str, object]) -> AuditLine:
        """One sealed line on disk, and the tip moved to it (lock held)."""
        tip = self._tip
        line = self._sealed(event, tip)
        data = canonical_json(line) + b"\n"
        self._write(data, tip.size)
        self._tip = _Tip(tip.seq + 1, str(line["hash"]), tip.size + len(data))
        bundle = line.get("bundle_sha256")
        self._bundle = bundle if isinstance(bundle, str) else self._bundle
        return line

    def _sealed(self, event: Mapping[str, object], tip: _Tip) -> AuditLine:
        try:
            line = seal({**event, "seq": tip.seq}, tip.head, self._key)
        except CanonicalJsonError as exc:
            raise AuditError(f"event is not canonical JSON: {exc}") from exc
        problem = _shape_problem(line)
        if problem is not None:
            raise AuditError(f"malformed audit event: {problem}")
        return line

    def _write(self, data: bytes, size: int) -> None:
        try:
            with self._path.open("ab") as handle:
                if handle.tell() != size:
                    raise AuditError(
                        f"audit file is {handle.tell()} bytes, expected {size}: "
                        "modified outside this writer"
                    )
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            self._failure = _roll_back(self._path, size)
            disabled = f"; {self._failure}; log disabled" if self._failure else ""
            raise AuditError(f"audit write failed: {exc}{disabled}") from exc
