"""Ed25519 signatures on rule sign-offs and on approvals (residual R1, docs/REDTEAM.md).

Every engineer has an Ed25519 key pair. The public keys live in the policy set's
``engineers.pub.yaml``, a compile input pinned under the manifest's ``sources``; the compiler
copies them into the manifest's ``engineer_keys``, so the bundle pin covers them and the gateway
and ``clausewall audit check`` read them from the pinned manifest only.

What is signed is canonical JSON (docs/CONTRACTS.md section 10) of a small payload:

- a sign-off (``signoff_payload``): the clause id, where it stands (file and line), the hash of
  its sentence, the sha256 of the *signed statement* (the summary, the assumed lines and the
  sha256 of the detail; ``clausewall.signoff_text.statement``), the status, the signer and the time;
- an approval (``approval_payload``): the request id, the approver, the held call exactly as
  the gateway holds it (requester, tool, resource, args_sha256, evaluated_as), the random nonce
  the gateway drew when it held the call, the sha256 of the bundle it runs, and the time the
  engineer signed it (the gateway's own time); all read from ``POST /pending``;
- an elevation (``elevation_payload``): the agent, its current session, the engineer, the bundle
  and the time signed, read from ``POST /pending {"agent"}``.

Lab identities: alice, bob and carol are fictional, and their private keys are committed under
``lab/keys/`` with ``lab-only-not-secret`` in the file name, like the lab bearer tokens. A key
file that says ``lab: true`` admits that its private halves are public; the flag is pinned into
the bundle, shown in every grant line, and reported by ``audit check``. The compiler refuses a
key file without ``lab: true`` that holds any lab public key: published keys can never pass as
real ones.
"""

import base64
import binascii
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

import clausewall
from clausewall.canonical import canonical_json, sha256_hex

KEYS_FILE = "engineers.pub.yaml"
MANIFEST_KEY = "engineer_keys"  # the manifest entry the compiler writes and the gateway reads
ALGORITHM = "ed25519"
SIGNOFF_TYPE = "clausewall.signoff.v1"
APPROVAL_TYPE = "clausewall.approval.v2"  # v2: bound to the bundle and to the hold's nonce
ELEVATION_TYPE = "clausewall.elevation.v1"
DEFINITIONS_TYPE = "clausewall.definitions.v1"  # the shared definitions, signed once a bundle
SIGNING_KEY_ENV = "CLAUSEWALL_SIGNING_KEY"  # path of the signer's own private key (PEM)
LAB_KEYS_ENV = "CLAUSEWALL_LAB_KEYS_DIR"
LAB_KEY_SUFFIX = ".ed25519.lab-only-not-secret.pem"
APPROVAL_MAX_AGE_SECONDS = 300  # an approval signature older than this (gateway time) is refused
ELEVATION_MAX_AGE_SECONDS = 300  # likewise an elevation signature
_PUBLIC_BYTES = 32
_PACKAGE_ROOT = Path(clausewall.__file__).resolve().parent.parent


class SigningError(ValueError):
    """A key or signature is unusable; nothing is signed and nothing counts."""


@dataclass(frozen=True)
class EngineerKeys:
    """Engineer id -> raw 32-byte Ed25519 public key; ``lab``: the private halves are public."""

    lab: bool
    keys: Mapping[str, bytes]

    def manifest_entry(self) -> dict[str, object]:
        encoded = {name: _b64(key) for name, key in sorted(self.keys.items())}
        return {"lab": self.lab, ALGORITHM: encoded}


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: object, what: str) -> bytes:
    if not isinstance(text, str):
        raise SigningError(f"{what} is not base64 text")
    try:
        return base64.b64decode(text.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError) as exc:
        raise SigningError(f"{what} is not base64") from exc


def key_id(public: bytes) -> str:
    """A short, stable name for a public key: ``ed25519:`` and 16 hex of its sha256."""
    return f"{ALGORITHM}:{sha256_hex(public)[:16]}"


def parse_engineer_keys(data: object, where: str = KEYS_FILE) -> EngineerKeys:
    """``{"lab": bool, "ed25519": {engineer: base64}}``, from the YAML file or the manifest."""
    if not isinstance(data, Mapping) or set(data) != {"lab", ALGORITHM}:
        raise SigningError(f"{where}: must hold exactly 'lab' and '{ALGORITHM}'")
    lab, table = data["lab"], data[ALGORITHM]
    if not isinstance(lab, bool):
        raise SigningError(f"{where}: 'lab' must be true or false")
    if not isinstance(table, Mapping) or not table:
        raise SigningError(f"{where}: '{ALGORITHM}' must map engineer ids to public keys")
    keys: dict[str, bytes] = {}
    for name, text in table.items():
        raw = _unb64(text, f"{where}: the key of {name!r}")
        if not isinstance(name, str) or len(raw) != _PUBLIC_BYTES:
            raise SigningError(f"{where}: the key of {name!r} is not a 32-byte Ed25519 key")
        keys[name] = raw
    if len(set(keys.values())) != len(keys):
        raise SigningError(f"{where}: two engineers share one key")
    return EngineerKeys(lab=lab, keys=keys)


def load_keys_file(data: bytes) -> EngineerKeys:
    try:
        parsed = yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise SigningError(f"{KEYS_FILE} is malformed: {exc}") from exc
    return parse_engineer_keys(parsed)


def keys_from_manifest(manifest: Mapping[str, object]) -> EngineerKeys | None:
    """The pinned keys of a bundle; None when its manifest carries none (nothing verifies)."""
    entry = manifest.get(MANIFEST_KEY)
    return None if entry is None else parse_engineer_keys(entry, f"manifest {MANIFEST_KEY}")


# --- what is signed ----------------------------------------------------------------------------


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
        "type": SIGNOFF_TYPE,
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
        "type": DEFINITIONS_TYPE,
        "definitions_sha256": definitions_sha256,
        "status": status,
        "signed_by": signed_by,
        "signed_at": signed_at,
    }


def approval_payload(
    *,
    request_id: str,
    approver: str,
    requester: str,
    tool: str,
    resource: str,
    args_sha256: str,
    evaluated_as: str | None,
    nonce: str,
    bundle_sha256: str,
    signed_at: str,
) -> dict[str, object]:
    return {
        "type": APPROVAL_TYPE,
        "request_id": request_id,
        "approver": approver,
        "requester": requester,
        "tool": tool,
        "resource": resource,
        "args_sha256": args_sha256,
        "evaluated_as": evaluated_as,
        "nonce": nonce,
        "bundle_sha256": bundle_sha256,
        "signed_at": signed_at,
    }


def approval_payload_of(
    record: Mapping[str, object], approver: str, signed_at: str, bundle_sha256: str
) -> dict[str, object]:
    """The approval payload for a held-request record as ``POST /pending`` shows it."""
    fields = ("request_id", "requester", "tool", "resource", "args_sha256", "nonce")
    values = {name: record.get(name) for name in fields}
    evaluated = record.get("evaluated_as")
    if not all(isinstance(v, str) for v in values.values()) or not (
        evaluated is None or isinstance(evaluated, str)
    ):
        raise SigningError("the held request is missing a field the signature covers")
    return approval_payload(
        approver=approver,
        signed_at=signed_at,
        evaluated_as=evaluated,
        bundle_sha256=bundle_sha256,
        **{k: str(v) for k, v in values.items()},
    )


def elevation_payload(
    *, agent: str, session_id: str, engineer: str, bundle_sha256: str, signed_at: str
) -> dict[str, object]:
    """What an elevation signs: this agent, in this session of it, by this engineer, under this
    bundle, at this gateway time. A new session or another bundle needs a new signature."""
    return {
        "type": ELEVATION_TYPE,
        "agent": agent,
        "session_id": session_id,
        "engineer": engineer,
        "bundle_sha256": bundle_sha256,
        "signed_at": signed_at,
    }


# --- signing and verifying ---------------------------------------------------------------------


def sign(private: Ed25519PrivateKey, payload: Mapping[str, object]) -> dict[str, str]:
    """The signature record: algorithm, key id and the base64 signature of the payload."""
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    value = private.sign(canonical_json(dict(payload)))
    return {"alg": ALGORITHM, "key_id": key_id(public), "value": _b64(value)}


def verify(
    keys: EngineerKeys, signer: str, payload: Mapping[str, object], signature: object
) -> str | None:
    """None when ``signature`` is ``signer``'s over exactly ``payload``; else why not."""
    public = keys.keys.get(signer)
    if public is None:
        return f"{signer!r} has no public key in {KEYS_FILE}"
    if not isinstance(signature, Mapping) or signature.get("alg") != ALGORITHM:
        return f"no {ALGORITHM} signature"
    if signature.get("key_id", key_id(public)) != key_id(public):
        return f"signed with key {signature.get('key_id')!r}, not {signer}'s pinned key"
    try:
        raw = _unb64(signature.get("value"), "the signature")
        Ed25519PublicKey.from_public_bytes(public).verify(raw, canonical_json(dict(payload)))
    except (SigningError, InvalidSignature, ValueError):
        return f"the signature does not verify against {signer}'s public key"
    return None


# --- private keys ------------------------------------------------------------------------------


def lab_keys_dir() -> Path:
    return Path(os.environ.get(LAB_KEYS_ENV) or _PACKAGE_ROOT / "lab" / "keys")


def lab_key_path(engineer: str) -> Path:
    return lab_keys_dir() / f"{engineer}{LAB_KEY_SUFFIX}"


def load_private_key(path: Path) -> Ed25519PrivateKey:
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as exc:
        raise SigningError(f"cannot read the private key {path}: {exc}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise SigningError(f"{path} is not an Ed25519 private key")
    return key


def public_bytes(private: Ed25519PrivateKey) -> bytes:
    return private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def lab_public_keys() -> frozenset[bytes]:
    """The public halves of every published lab key: never acceptable as a real key."""
    directory = lab_keys_dir()
    paths = sorted(directory.glob(f"*{LAB_KEY_SUFFIX}")) if directory.is_dir() else []
    return frozenset(public_bytes(load_private_key(path)) for path in paths)


def check_not_lab(keys: EngineerKeys) -> None:
    """A key file that does not say ``lab: true`` must not hold a published lab key."""
    if keys.lab:
        return
    published = sorted(n for n, k in keys.keys.items() if k in lab_public_keys())
    if published:
        raise SigningError(
            f"{KEYS_FILE} says lab: false but the keys of {', '.join(published)} are lab keys "
            f"whose private halves are published in {lab_keys_dir()}"
        )


def signing_key(
    engineer: str, keys: EngineerKeys, explicit: Path | None = None
) -> Ed25519PrivateKey:
    """``engineer``'s private key: ``explicit``, else ``$CLAUSEWALL_SIGNING_KEY``, else (only
    when the pinned key file is a lab one) the committed lab key. It must match the pinned
    public key, so a wrong key fails here, not later at the gateway."""
    from_env = os.environ.get(SIGNING_KEY_ENV)
    chosen = explicit or (Path(from_env) if from_env else None)
    if chosen is None and keys.lab:
        chosen = lab_key_path(engineer)
    if chosen is None:
        raise SigningError(f"no private key for {engineer}: pass --key or set ${SIGNING_KEY_ENV}")
    private = load_private_key(chosen)
    if keys.keys.get(engineer) != public_bytes(private):
        raise SigningError(f"{chosen} is not the key pinned for {engineer} in {KEYS_FILE}")
    return private


def approver_key(engineer: str, explicit: Path | None = None) -> Ed25519PrivateKey:
    """The approving engineer's private key, client side: ``explicit``, else
    ``$CLAUSEWALL_SIGNING_KEY``, else their committed lab key if there is one. The gateway
    checks it against the key pinned in its bundle; a lab key counts only in a lab bundle."""
    from_env = os.environ.get(SIGNING_KEY_ENV)
    chosen = explicit or (Path(from_env) if from_env else lab_key_path(engineer))
    if not chosen.exists():
        raise SigningError(f"no private key for {engineer}: pass --key or set ${SIGNING_KEY_ENV}")
    return load_private_key(chosen)


def _seen(lookup: Mapping[str, object]) -> tuple[str, str, str]:
    """Who the gateway says is looking, its time and its bundle: what every signature names."""
    viewer, signed_at = lookup.get("viewer"), lookup.get("gateway_time")
    bundle = lookup.get("bundle_sha256")
    if not all(isinstance(v, str) for v in (viewer, signed_at, bundle)):
        raise SigningError(
            "the gateway did not say who is looking, when and under which bundle "
            "(viewer, gateway_time, bundle_sha256)"
        )
    return str(viewer), str(signed_at), str(bundle)


def sign_approval(
    lookup: Mapping[str, object], record: Mapping[str, object], key: Ed25519PrivateKey
) -> dict[str, str]:
    """The ``signature`` of ``POST /approvals`` for one held ``record`` of a ``POST /pending``
    reply (``lookup``): signed by ``viewer`` at the ``gateway_time`` the reply names, under its
    ``bundle_sha256``."""
    viewer, signed_at, bundle = _seen(lookup)
    payload = approval_payload_of(record, viewer, signed_at, bundle)
    return {"signed_at": signed_at, **sign(key, payload)}


def sign_elevation(lookup: Mapping[str, object], key: Ed25519PrivateKey) -> dict[str, str]:
    """The ``signature`` of ``POST /elevations`` from a ``POST /pending {"agent"}`` reply
    (``lookup``): the agent and its current session, signed by ``viewer`` at ``gateway_time``."""
    viewer, signed_at, bundle = _seen(lookup)
    agent, session_id = lookup.get("agent"), lookup.get("session_id")
    if not isinstance(agent, str) or not isinstance(session_id, str):
        raise SigningError("the gateway did not name the agent and its session (agent, session_id)")
    payload = elevation_payload(
        agent=agent,
        session_id=session_id,
        engineer=viewer,
        bundle_sha256=bundle,
        signed_at=signed_at,
    )
    return {"signed_at": signed_at, **sign(key, payload)}


def _lab_key_of(lookup: Mapping[str, object]) -> Ed25519PrivateKey | None:
    viewer = lookup.get("viewer")
    path = lab_key_path(viewer) if isinstance(viewer, str) else None
    return load_private_key(path) if path is not None and path.exists() else None


def lab_approval(lookup: Mapping[str, object]) -> dict[str, str] | None:
    """For the scripted lab engineers: the signature of the first record of ``lookup`` with the
    viewer's lab key, or None when there is no such record, no lab key or the lookup lacks a
    field the signature covers (the gateway then refuses the approval as unsigned)."""
    requests = lookup.get("requests")
    record = requests[0] if isinstance(requests, list) and requests else None
    key = _lab_key_of(lookup)
    if not isinstance(record, Mapping) or key is None:
        return None
    try:
        return sign_approval(lookup, record, key)
    except SigningError:
        return None


def lab_elevation(lookup: Mapping[str, object]) -> dict[str, str] | None:
    """For the scripted lab engineers: the elevation signature of a ``POST /pending {"agent"}``
    reply with the viewer's lab key, or None (the gateway then refuses it as unsigned)."""
    key = _lab_key_of(lookup)
    if key is None:
        return None
    try:
        return sign_elevation(lookup, key)
    except SigningError:
        return None
