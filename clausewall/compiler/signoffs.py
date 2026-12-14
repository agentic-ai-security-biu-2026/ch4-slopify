"""The sign-off store (``policies/signoff.json``): clause id -> the ``Signoff`` a human gave.

Each entry holds the exact back-translation that was signed. The build compares it with today's
back-translation, so a signature never carries over to a rule that now means something else.
An entry whose clause is no longer in the runbook blocks the build until it is removed on purpose
(``clausewall signoff --remove``), so a signed rule never disappears silently. The store is plain
JSON, not a cryptographic signature: whoever can write it can forge it (residual risk R1).
"""

import json
from pathlib import Path

from pydantic import TypeAdapter

from clausewall.compiler.ir import Signoff, Slug

STORE_NAME = "signoff.json"
_STORE = TypeAdapter(dict[Slug, Signoff])


def load_signoffs(path: Path) -> dict[str, Signoff]:
    """Every stored sign-off; a missing store means nothing is signed yet."""
    if not path.exists():
        return {}
    return _STORE.validate_json(path.read_bytes())


def _write(path: Path, store: dict[str, Signoff]) -> None:
    data = {
        cid: entry.model_dump(mode="json") for cid, entry in _STORE.validate_python(store).items()
    }
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def record_signoff(path: Path, clause_id: str, signoff: Signoff) -> None:
    """Store ``signoff`` for ``clause_id``, replacing any earlier one; other entries are kept."""
    _write(path, {**load_signoffs(path), clause_id: signoff})


def delete_signoff(path: Path, clause_id: str) -> None:
    """Drop the entry of ``clause_id``; other entries are kept."""
    _write(path, {cid: s for cid, s in load_signoffs(path).items() if cid != clause_id})
