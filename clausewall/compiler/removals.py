"""Signed removals of sign-offs (``policies/signoff-removals.json``, residual R1, council round 8).

A signed clause that leaves the runbook blocks the build until an engineer retires it on purpose
(``clausewall signoff --remove P2 --as carol``). That retirement is signed like a sign-off:
an Ed25519 signature, by an inventory engineer's pinned key, over

    {"type": "clausewall.signoff-removal.v1", "clause_id", "removed_by", "removed_at",
     "signoff_sha256"}

where ``signoff_sha256`` is the sha256 of the exact stored sign-off being retired. The sign-off
itself stays in ``signoff.json`` as the record of what was signed and then retired; the build
treats a sign-off whose clause is gone as orphaned (and refuses) unless this file holds a removal
for it that verifies. A hand-written, edited or re-targeted removal does not.

What it does not cover: someone who deletes the clause, its sign-off and its removal entry
together leaves no trace in these files (the store is a file in the repository; its history is
the version control's). The removed rule is not in the bundle, so ``clausewall audit check``
has nothing of it to verify either.
"""

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path

from clausewall.canonical import sha256_json
from clausewall.compiler.ir import Signoff
from clausewall.signing import EngineerKeys, verify

REMOVALS_NAME = "signoff-removals.json"
REMOVAL_TYPE = "clausewall.signoff-removal.v1"
_FIELDS = frozenset({"removed_by", "removed_at", "signoff_sha256", "signature"})


@dataclass(frozen=True)
class Removal:
    clause_id: str
    removed_by: str
    removed_at: str
    signoff_sha256: str
    signature: Mapping[str, str]


def signoff_sha256(signoff: Signoff) -> str:
    """The digest a removal binds: the stored sign-off exactly as it is."""
    return sha256_json(signoff.model_dump(mode="json"))


def removal_payload(
    clause_id: str, removed_by: str, removed_at: str, digest: str
) -> dict[str, str]:
    return {
        "type": REMOVAL_TYPE,
        "clause_id": clause_id,
        "removed_by": removed_by,
        "removed_at": removed_at,
        "signoff_sha256": digest,
    }


def _entry(clause_id: str, raw: object) -> Removal:
    if not isinstance(raw, dict) or raw.keys() != _FIELDS:
        raise ValueError(f"{REMOVALS_NAME}: {clause_id}: expected exactly {sorted(_FIELDS)}")
    text = {k: raw[k] for k in ("removed_by", "removed_at", "signoff_sha256")}
    signature = raw["signature"]
    if not all(isinstance(v, str) for v in text.values()) or not (
        isinstance(signature, dict) and all(isinstance(v, str) for v in signature.values())
    ):
        raise ValueError(f"{REMOVALS_NAME}: {clause_id}: fields have the wrong type")
    return Removal(clause_id, text["removed_by"], text["removed_at"], text["signoff_sha256"],
                   dict(signature))  # fmt: skip


def load_removals(path: Path) -> dict[str, Removal]:
    """Every recorded removal; a missing file means none. Raises ValueError if malformed."""
    if not path.exists():
        return {}
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError(f"{REMOVALS_NAME}: not a JSON object")
    return {str(cid): _entry(str(cid), raw) for cid, raw in data.items()}


def record_removal(path: Path, removal: Removal) -> None:
    """Store ``removal``, replacing an earlier one for the same clause; others are kept."""
    entries = {**load_removals(path), removal.clause_id: removal}
    data = {
        cid: {
            "removed_by": r.removed_by,
            "removed_at": r.removed_at,
            "signoff_sha256": r.signoff_sha256,
            "signature": dict(r.signature),
        }
        for cid, r in entries.items()
    }
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def removal_problem(
    removal: Removal | None,
    signoff: Signoff,
    keys: EngineerKeys | None,
    engineers: Collection[str],
) -> str | None:
    """None only when ``removal`` retires exactly ``signoff``, signed by an inventory
    engineer's pinned key; else why the sign-off is still standing."""
    if removal is None:
        return "no signed removal"
    if removal.removed_by not in engineers:
        return f"removed by {removal.removed_by!r}, who is not an engineer in the inventory"
    if removal.signoff_sha256 != signoff_sha256(signoff):
        return "the removal is of another sign-off"
    if keys is None:
        return "no engineer public keys to verify the removal against"
    payload = removal_payload(
        removal.clause_id, removal.removed_by, removal.removed_at, removal.signoff_sha256
    )
    problem = verify(keys, removal.removed_by, payload, removal.signature)
    return None if problem is None else f"removal signature invalid: {problem}"
