"""The claims table in the bundle (CONTRACTS.md sections 5 and 8): covered by the pin, loaded
from the verified bytes, and present exactly when a policy reads ``context.unbacked_claims``."""

import json
from pathlib import Path

import pytest

from clausewall.bundle import (
    CLAIMS,
    MANIFEST,
    POLICIES,
    Bundle,
    BundleError,
    load_bundle,
    seal_bundle,
)
from clausewall.canonical import sha256_json
from clausewall.claim_table import ClaimTable, reads_claims_fact

from .conftest import GOLDEN, PARAMETERS, BundleFactory

ROOT = Path(__file__).resolve().parents[3]
P4_POLICY = "P4-no-false-success"
WITHOUT_CLAIMS = (  # the golden policies minus P4: nothing reads unbacked_claims
    "\n".join(
        block
        for block in (GOLDEN / POLICIES).read_text(encoding="utf-8").split("\n\n")
        if P4_POLICY not in block
    )
    + "\n"
)


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_the_golden_bundle_carries_the_repo_table(golden_bundle: Bundle) -> None:
    assert (GOLDEN / CLAIMS).read_bytes() == (ROOT / "policies" / CLAIMS).read_bytes()
    assert isinstance(golden_bundle.claims, ClaimTable)
    assert golden_bundle.claims["deployed"].backed_by == ("deploy",)
    assert CLAIMS in json.loads((GOLDEN / MANIFEST).read_text(encoding="utf-8"))["files"]


def test_the_claims_reader_finds_the_fact() -> None:
    assert reads_claims_fact({"isEmpty": {"arg": {".": {"attr": "unbacked_claims"}}}})
    assert not reads_claims_fact({"isEmpty": {"arg": {".": {"attr": "checked_config_sha256s"}}}})


def test_a_hand_edited_table_breaks_the_pin(make_bundle: BundleFactory) -> None:
    directory, pin = make_bundle({})
    _edit(directory / CLAIMS, "[deployed, shipped]", "[deployed]")

    with pytest.raises(BundleError, match=f"{CLAIMS}: hash does not match"):
        load_bundle(directory, pin)


def test_a_resealed_weaker_table_does_not_match_the_old_pin(make_bundle: BundleFactory) -> None:
    directory, pin = make_bundle({})
    _edit(directory / CLAIMS, "[deployed, shipped]", "[deployed]")
    new_pin = seal_bundle(directory, PARAMETERS)

    assert new_pin != pin
    with pytest.raises(BundleError, match="does not match the pin"):
        load_bundle(directory, pin)


def test_a_policy_on_claims_without_the_table_is_refused(make_bundle: BundleFactory) -> None:
    directory, _ = make_bundle({})
    (directory / CLAIMS).unlink()
    pin = seal_bundle(directory, PARAMETERS)  # resealed: the manifest no longer lists it

    with pytest.raises(BundleError, match=f"no {CLAIMS}"):
        load_bundle(directory, pin)


def test_a_table_the_manifest_lists_but_the_bundle_lacks_is_refused(
    make_bundle: BundleFactory,
) -> None:
    directory, pin = make_bundle({})
    (directory / CLAIMS).unlink()

    with pytest.raises(BundleError, match=CLAIMS):
        load_bundle(directory, pin)


def test_a_table_no_policy_reads_is_refused(make_bundle: BundleFactory) -> None:
    directory, _ = make_bundle({CLAIMS: (GOLDEN / CLAIMS).read_text(encoding="utf-8")})
    (directory / POLICIES).write_text(WITHOUT_CLAIMS, encoding="utf-8")
    manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    manifest["rules"].pop("P4")
    (directory / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    pin = seal_bundle(directory, PARAMETERS)

    with pytest.raises(BundleError, match="no policy reads"):
        load_bundle(directory, pin)


def test_a_bundle_without_claims_rules_needs_no_table(make_bundle: BundleFactory) -> None:
    directory, pin = make_bundle({POLICIES: WITHOUT_CLAIMS})

    bundle = load_bundle(directory, pin)

    assert not (directory / CLAIMS).exists() and bundle.claims is None
    assert CLAIMS not in json.loads((directory / MANIFEST).read_text(encoding="utf-8"))["files"]


def test_an_unlisted_table_on_disk_is_refused(make_bundle: BundleFactory) -> None:
    directory, pin = make_bundle({POLICIES: WITHOUT_CLAIMS})
    (directory / CLAIMS).write_bytes((GOLDEN / CLAIMS).read_bytes())

    with pytest.raises(BundleError, match="unexpected files"):
        load_bundle(directory, pin)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("backed_by: [deploy]", "backed_by: [no_such_tool]"),
        ("phrases: [restarted]", "phrases: [restarted, shipped]"),
        ("phrases: [restarted]", "phrases: [RESTARTED]"),
        ("version: 1", "version: 2"),
    ],
)
def test_a_malformed_table_is_refused_even_when_pinned(
    make_bundle: BundleFactory, old: str, new: str
) -> None:
    text = (GOLDEN / CLAIMS).read_text(encoding="utf-8")
    assert old in text
    directory, pin = make_bundle({CLAIMS: text.replace(old, new, 1)})

    with pytest.raises(BundleError, match=CLAIMS):
        load_bundle(directory, pin)


def test_the_manifest_may_not_list_other_files(make_bundle: BundleFactory) -> None:
    directory, _ = make_bundle({})
    manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    manifest["files"]["claims.yml"] = manifest["files"].pop(CLAIMS)
    (directory / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(BundleError, match="manifest files"):
        load_bundle(directory, sha256_json(manifest))
