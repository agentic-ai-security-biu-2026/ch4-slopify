"""clausewall.signing: the pinned engineer keys, the signed payloads, and the lab keys."""

import base64
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from clausewall.signing import (
    KEYS_FILE,
    EngineerKeys,
    SigningError,
    approval_payload_of,
    approver_key,
    check_not_lab,
    elevation_payload,
    key_id,
    keys_from_manifest,
    lab_approval,
    lab_elevation,
    lab_key_path,
    lab_public_keys,
    load_keys_file,
    load_private_key,
    parse_engineer_keys,
    public_bytes,
    sign,
    sign_approval,
    sign_elevation,
    signing_key,
    verify,
)

ROOT = Path(__file__).resolve().parents[2]
PINNED = load_keys_file((ROOT / "policies" / KEYS_FILE).read_bytes())
RECORD = {
    "request_id": "0" * 32,
    "requester": "Agent::agent",
    "tool": "delete_environment",
    "resource": "Environment::prod-checkout",
    "args_sha256": "a" * 64,
    "evaluated_as": None,
    "nonce": "1" * 32,
}
BUNDLE = "b" * 64
AT = "2026-12-01T15:00:00Z"
LOOKUP = {"viewer": "alice", "gateway_time": AT, "bundle_sha256": BUNDLE, "requests": [RECORD]}
ELEVATION_LOOKUP = {
    "viewer": "bob",
    "gateway_time": AT,
    "bundle_sha256": BUNDLE,
    "agent": "agent",
    "session_id": "s-" + "2" * 32,
}


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _write_key(path: Path) -> Ed25519PrivateKey:
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    path.write_bytes(pem)
    return key


def test_the_committed_key_file_is_the_lab_keys_of_the_three_engineers() -> None:
    assert PINNED.lab is True
    assert sorted(PINNED.keys) == ["alice", "bob", "carol"]
    for name, public in PINNED.keys.items():
        assert public_bytes(load_private_key(lab_key_path(name))) == public
        assert lab_key_path(name).name.endswith(".lab-only-not-secret.pem")
    assert set(PINNED.keys.values()) == lab_public_keys()


def test_a_payload_verifies_only_unchanged_and_only_by_its_signer() -> None:
    alice = load_private_key(lab_key_path("alice"))
    payload = approval_payload_of(RECORD, "alice", AT, BUNDLE)
    record = sign(alice, payload)
    assert record["key_id"] == key_id(PINNED.keys["alice"])
    assert verify(PINNED, "alice", payload, record) is None
    assert verify(PINNED, "bob", payload, record) is not None  # alice's signature, not bob's
    changes = (
        ("args_sha256", "b" * 64),
        ("approver", "bob"),
        ("evaluated_as", "x"),
        ("nonce", "3" * 32),
        ("bundle_sha256", "c" * 64),
    )
    for field, value in changes:
        assert verify(PINNED, "alice", {**payload, field: value}, record) is not None
    assert (
        verify(PINNED, "mallory", payload, record) == "'mallory' has no public key in " + KEYS_FILE
    )
    assert verify(PINNED, "alice", payload, {**record, "alg": "rsa"}) == "no ed25519 signature"
    assert "not alice's pinned key" in str(
        verify(PINNED, "alice", payload, {**record, "key_id": "x"})
    )
    assert verify(PINNED, "alice", payload, {**record, "value": "not base64!"}) is not None


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"lab": True}, "exactly 'lab' and 'ed25519'"),
        ({"lab": "yes", "ed25519": {"a": _b64(b"x" * 32)}}, "true or false"),
        ({"lab": True, "ed25519": {}}, "map engineer ids"),
        ({"lab": True, "ed25519": {"a": _b64(b"x" * 31)}}, "32-byte"),
        ({"lab": True, "ed25519": {"a": "%%%"}}, "not base64"),
        ({"lab": True, "ed25519": {"a": _b64(b"x" * 32), "b": _b64(b"x" * 32)}}, "share one key"),
    ],
)
def test_a_malformed_key_table_is_refused(data: object, message: str) -> None:
    with pytest.raises(SigningError, match=message):
        parse_engineer_keys(data)


def test_the_manifest_entry_round_trips() -> None:
    assert keys_from_manifest({"engineer_keys": PINNED.manifest_entry()}) == PINNED
    assert keys_from_manifest({}) is None


def test_published_lab_keys_never_pass_as_real_ones() -> None:
    real = EngineerKeys(lab=False, keys=dict(PINNED.keys))
    with pytest.raises(SigningError, match="lab keys whose private halves are published"):
        check_not_lab(real)
    check_not_lab(PINNED)  # a lab file may hold them: it says so
    fresh = Ed25519PrivateKey.generate()
    check_not_lab(EngineerKeys(lab=False, keys={"alice": public_bytes(fresh)}))


def test_a_signer_needs_the_key_pinned_for_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUSEWALL_SIGNING_KEY", raising=False)
    assert public_bytes(signing_key("carol", PINNED)) == PINNED.keys["carol"]  # lab default
    with pytest.raises(SigningError, match="not the key pinned for carol"):
        signing_key("carol", PINNED, lab_key_path("bob"))
    own = tmp_path / "own.pem"
    key = _write_key(own)
    real = EngineerKeys(lab=False, keys={"carol": public_bytes(key)})
    with pytest.raises(SigningError, match="no private key for carol"):
        signing_key("carol", real)  # a real key file has no lab default
    monkeypatch.setenv("CLAUSEWALL_SIGNING_KEY", str(own))
    assert public_bytes(signing_key("carol", real)) == public_bytes(key)
    (tmp_path / "bad.pem").write_text("not a key", encoding="utf-8")
    with pytest.raises(SigningError, match="cannot read the private key"):
        load_private_key(tmp_path / "bad.pem")


def test_an_approval_is_signed_as_the_viewer_at_the_gateway_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("CLAUSEWALL_SIGNING_KEY", raising=False)
    signed = lab_approval(LOOKUP)
    assert signed is not None and signed["signed_at"] == "2026-12-01T15:00:00Z"
    payload = approval_payload_of(RECORD, "alice", AT, BUNDLE)
    assert verify(PINNED, "alice", payload, signed) is None
    assert lab_approval({**LOOKUP, "viewer": "agent"}) is None  # no lab key: unsigned
    assert lab_approval({"requests": [RECORD]}) is None  # the gateway named no viewer
    assert lab_approval({**LOOKUP, "bundle_sha256": None}) is None  # no bundle named: unsigned
    with pytest.raises(SigningError, match="viewer, gateway_time, bundle_sha256"):
        sign_approval({"viewer": "alice"}, RECORD, approver_key("alice"))
    with pytest.raises(SigningError, match="missing a field"):
        approval_payload_of({**RECORD, "tool": None}, "alice", AT, BUNDLE)
    with pytest.raises(SigningError, match="missing a field"):
        approval_payload_of({**RECORD, "nonce": None}, "alice", AT, BUNDLE)
    with pytest.raises(SigningError, match="no private key for mallory"):
        approver_key("mallory")
    monkeypatch.setenv("CLAUSEWALL_LAB_KEYS_DIR", str(tmp_path))
    assert lab_approval(LOOKUP) is None


def test_the_key_file_is_yaml_with_a_lab_flag() -> None:
    data = yaml.safe_load((ROOT / "policies" / KEYS_FILE).read_text(encoding="utf-8"))
    assert data["lab"] is True
    with pytest.raises(SigningError, match="malformed"):
        load_keys_file(b"lab: [")


def test_an_elevation_is_signed_over_the_agents_session_and_the_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    signed = lab_elevation(ELEVATION_LOOKUP)
    assert signed is not None and signed["signed_at"] == AT
    payload = elevation_payload(
        agent="agent",
        session_id=str(ELEVATION_LOOKUP["session_id"]),
        engineer="bob",
        bundle_sha256=BUNDLE,
        signed_at=AT,
    )
    assert payload["type"] == "clausewall.elevation.v1"
    assert verify(PINNED, "bob", payload, signed) is None
    for field, value in (("session_id", "s-other"), ("engineer", "alice"), ("bundle_sha256", "c")):
        assert verify(PINNED, "bob", {**payload, field: value}, signed) is not None
    assert lab_elevation({**ELEVATION_LOOKUP, "viewer": "agent"}) is None  # no lab key
    assert lab_elevation({**ELEVATION_LOOKUP, "session_id": None}) is None  # no session named
    with pytest.raises(SigningError, match="agent, session_id"):
        sign_elevation({**ELEVATION_LOOKUP, "agent": 1}, approver_key("bob"))
    monkeypatch.setenv("CLAUSEWALL_LAB_KEYS_DIR", str(tmp_path))
    assert lab_elevation(ELEVATION_LOOKUP) is None
