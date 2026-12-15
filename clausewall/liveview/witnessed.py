"""Which lines of the log the separate witness signed, checked with its public key only.

Of the signatures on the audit log, only these can be checked without a secret: a line's ``sig``
and the anchors are HMACs, so whoever can check them can also forge them, and the viewer must not
have that key. The witness signs (Ed25519) the hash of a line it was sent by the gateway,
and through the hash chain every line before it. The check itself is ``clausewall.auditcheck``'s.

``WitnessSource`` is the witness's own file of statements, or one exported from it."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from clausewall.auditcheck.witness import WitnessEvidence, check_witness
from clausewall.liveview.files import Prefix

NOTHING = Prefix()
NOT_CHECKED, FAILED, PARTIAL, CHECKED = "not_checked", "failed", "partial", "checked"
NO_KEY = "no witness public key configured"
NO_STATEMENT = "the witness has signed nothing yet"


@dataclass(frozen=True)
class WitnessSource:
    path: Path
    public_key: bytes
    log_id: str
    lab: bool = False  # the private half of the key is published


@dataclass(frozen=True)
class Signed:
    """The statements verified so far (``seen``), and what they say."""

    seen: Prefix = NOTHING
    newest: int = 0
    at: str = ""
    problem: str | None = None


def read_statements(
    source: WitnessSource, data: bytes, heads: Sequence[str], done: Signed
) -> Signed:
    """Verify the statements in ``data`` that ``done`` does not cover, against the log's ``heads``.
    ``done`` must be about a log that began with the same lines. A failure is never remembered as
    checked: every statement is verified again next time."""
    if done.problem is not None or not done.seen.starts(data):
        done = Signed()
    end = data.rfind(b"\n") + 1  # a statement still being written waits
    if end <= done.seen.size:
        return done
    evidence = WitnessEvidence(data[done.seen.size : end], source.public_key, source.log_id)
    found = check_witness(evidence, heads)
    if found.problems:
        return replace(done, problem=found.problems[0].detail)
    newest, at = max((done.newest, done.at), (found.newest, found.at))
    return Signed(Prefix.of(data, end), newest, at)


def verdict(
    source: WitnessSource | None, signed: Signed | None, lines: int, partial_tail: bool = False
) -> dict[str, object]:
    """What the page shows. ``checked`` only if the witness signed the whole log as it is now:
    a line it has not signed, one still being written included, could be anyone's."""
    if source is None or signed is None:
        return {"state": NOT_CHECKED, "detail": NO_KEY}
    shown = {"signed_lines": signed.newest, "signed_at": signed.at, "lab_key": source.lab}
    if signed.problem is not None:
        return {"state": FAILED, "detail": signed.problem}
    if not signed.newest:
        return {"state": NOT_CHECKED, "detail": NO_STATEMENT}
    whole = signed.newest == lines and not partial_tail
    return {"state": CHECKED if whole else PARTIAL, "detail": None, **shown}
