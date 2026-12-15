"""The public keys a bundle pins are engineers' keys, checked again when the gateway loads it."""

import json
import shutil
from pathlib import Path

import pytest

from clausewall.bundle import MANIFEST, BundleError, load_bundle
from clausewall.canonical import sha256_json

DEMO_BUNDLE = Path(__file__).resolve().parents[3] / "build" / "demo-bundle"


@pytest.mark.parametrize("holder", ["agent", "mallory"])
def test_a_key_pinned_to_someone_who_is_no_engineer_is_refused(tmp_path: Path, holder: str) -> None:
    """Even under a matching pin: an agent with a pinned key could sign its own approvals."""
    copy = tmp_path / "bundle"
    shutil.copytree(DEMO_BUNDLE, copy)
    manifest = json.loads((copy / MANIFEST).read_text(encoding="utf-8"))
    keys = manifest["engineer_keys"]["ed25519"]
    keys[holder] = keys.pop("carol")
    (copy / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(BundleError, match="keys for principals that are not engineers"):
        load_bundle(copy, sha256_json(manifest))
