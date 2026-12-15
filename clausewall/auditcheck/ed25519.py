"""The checker's own Ed25519 verification of sign-offs, approvals and elevations (residual R1).

Written from docs/CONTRACTS.md (sections 2.3, 2.4, 8, 10), not imported from
``clausewall.signing`` or ``clausewall.signoff_text.statement``: a bug there cannot make a forged
signature pass both the gateway (or compiler) and this checker. It builds each signed payload,
encodes it as canonical JSON and verifies it with ``cryptography`` directly, by the key the
bundle's manifest pins under ``engineer_keys``. ``tests/unit/auditcheck/test_ed25519.py`` checks
that the two implementations agree on recorded payloads.
"""

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ALG = "ed25519"
MANIFEST_ENTRY = "engineer_keys"
SIGNOFF = "clausewall.signoff.v1"
APPROVAL = "clausewall.approval.v2"
ELEVATION = "clausewall.elevation.v1"
DEFINITIONS = "clausewall.definitions.v1"
_KEY_BYTES = 32


class PinnedKeyError(ValueError):
    """The manifest's ``engineer_keys`` entry is malformed."""


@dataclass(frozen=True)
class PinnedKeys:
    """Engineer id -> raw Ed25519 public key; ``lab``: the private halves are published."""

    lab: bool
    keys: Mapping[str, bytes]


def canonical(obj: object) -> bytes:
    """CONTRACTS.md section 10 (the payloads hold only str, int, bool and null)."""
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return text.encode("utf-8")


def _b64(text: object) -> bytes | None:
    if not isinstance(text, str):
        return None
    try:
        return base64.b64decode(text.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError):
        return None


def pinned_keys(manifest: Mapping[str, object]) -> PinnedKeys | None:
    """``{"lab": bool, "ed25519": {engineer: base64}}`` from the manifest; None when absent."""
    entry = manifest.get(MANIFEST_ENTRY)
    if entry is None:
        return None
    if not isinstance(entry, Mapping) or set(entry) != {"lab", ALG}:
        raise PinnedKeyError(f"must hold exactly 'lab' and '{ALG}'")
    lab, table = entry["lab"], entry[ALG]
    if not isinstance(lab, bool) or not isinstance(table, Mapping) or not table:
        raise PinnedKeyError(f"'lab' must be a boolean and '{ALG}' a non-empty table")
    keys: dict[str, bytes] = {}
    for name, text in table.items():
        raw = _b64(text)
        if not isinstance(name, str) or raw is None or len(raw) != _KEY_BYTES:
            raise PinnedKeyError(f"the key of {name!r} is not a 32-byte Ed25519 key")
        keys[name] = raw
    if len(set(keys.values())) != len(keys):
        raise PinnedKeyError("two engineers share one key")
    return PinnedKeys(lab=lab, keys=keys)


def key_name(public: bytes) -> str:
    """``ed25519:`` and the first 16 hex of the key's sha256."""
    return f"{ALG}:{hashlib.sha256(public).hexdigest()[:16]}"


def verify(
    keys: PinnedKeys, signer: str, payload: Mapping[str, object], signature: object
) -> str | None:
    """None when ``signature`` (``{"alg", "key_id"?, "value"}``) is ``signer``'s pinned key's
    over exactly the canonical JSON of ``payload``; else why not."""
    public = keys.keys.get(signer)
    if public is None:
        return f"{signer!r} has no pinned public key"
    if not isinstance(signature, Mapping) or signature.get("alg") != ALG:
        return f"no {ALG} signature"
    if "key_id" in signature and signature["key_id"] != key_name(public):
        return f"signed with key {signature['key_id']!r}, not {signer}'s pinned key"
    raw = _b64(signature.get("value"))
    try:
        if raw is None:
            raise InvalidSignature
        Ed25519PublicKey.from_public_bytes(public).verify(raw, canonical(dict(payload)))
    except (InvalidSignature, ValueError, TypeError):
        return f"the signature does not verify against {signer}'s public key"
    return None


def signoff_payload(
    *,
    clause_id: str,
    file: str,
    line: int,
    source_sha256: str,
    statement_sha256: str,
    status: str,
    signed_by: str,
    signed_at: str,
) -> dict[str, object]:
    return {
        "type": SIGNOFF,
        "clause_id": clause_id,
        "file": file,
        "line": line,
        "source_sha256": source_sha256,
        "statement_sha256": statement_sha256,
        "status": status,
        "signed_by": signed_by,
        "signed_at": signed_at,
    }


def definitions_payload(
    *, definitions_sha256: str, status: str, signed_by: str, signed_at: str
) -> dict[str, object]:
    """What the sign-off of the shared definitions signs (``clausewall.signoff_text.definitions``):
    the sha256 of their text, the status, the signer and the time. Its own type, so it can
    never be replayed as a clause sign-off or the reverse."""
    return {
        "type": DEFINITIONS,
        "definitions_sha256": definitions_sha256,
        "status": status,
        "signed_by": signed_by,
        "signed_at": signed_at,
    }


def approval_payload(
    grant: Mapping[str, object], signature: Mapping[str, object], bundle: str
) -> dict[str, object]:
    """What an approval grant line's signature must cover (CONTRACTS.md 2.3): the held call the
    line names, the requester and nonce its signature records, the checked bundle, ``signed_at``."""
    evaluated = grant.get("evaluated_as")
    return {
        "type": APPROVAL,
        "request_id": str(grant.get("request_id")),
        "approver": str(grant.get("approver")),
        "requester": str(signature.get("requester")),
        "tool": str(grant.get("tool")),
        "resource": str(grant.get("resource")),
        "args_sha256": str(grant.get("args_sha256")),
        "evaluated_as": evaluated if isinstance(evaluated, str) else None,
        "nonce": str(signature.get("nonce")),
        "bundle_sha256": bundle,
        "signed_at": str(signature.get("signed_at")),
    }


def elevation_payload(
    grant: Mapping[str, object], engineer: str, signature: Mapping[str, object], bundle: str
) -> dict[str, object]:
    """What an elevation grant line's signature must cover (CONTRACTS.md 2.4)."""
    return {
        "type": ELEVATION,
        "agent": str(grant.get("agent")),
        "session_id": str(grant.get("session_id")),
        "engineer": engineer,
        "bundle_sha256": bundle,
        "signed_at": str(signature.get("signed_at")),
    }
