"""Shared fixtures: the golden bundle and a factory for small sealed bundles in tmp_path."""

import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from clausewall.bundle import BASELINE_CLAUSE, MANIFEST, POLICIES, Bundle, load_bundle, seal_bundle
from clausewall.canonical import sha256_json

GOLDEN = Path(__file__).resolve().parents[2] / "golden" / "bundle"
PARAMETERS = {"approval_max_age_seconds": 1800}
SIGNOFF = {"status": "approved", "signed_by": "carol", "signed_at": "2026-12-13T09:00:00Z"}
_ID_AND_CLAUSE = re.compile(r'@id\("([^"]*)"\)\s*@clause\("([^"]*)"\)')

BundleFactory = Callable[..., tuple[Path, str]]


def signed_rules(policies: str) -> dict[str, object]:
    """Manifest ``rules`` approving every runbook clause that ``policies`` cite (test-only)."""
    rules: dict[str, list[str]] = {}
    for policy_id, clause in _ID_AND_CLAUSE.findall(policies):
        if clause != BASELINE_CLAUSE:
            rules.setdefault(clause, []).append(policy_id)
    return {
        c: {"parsed_by": "manual", "policies": ids, "signoff": SIGNOFF} for c, ids in rules.items()
    }


def golden_pin() -> str:
    return sha256_json(json.loads((GOLDEN / MANIFEST).read_text(encoding="utf-8")))


@pytest.fixture(scope="session")
def golden_bundle() -> Bundle:
    return load_bundle(GOLDEN, golden_pin())


@pytest.fixture
def make_bundle(tmp_path: Path) -> BundleFactory:
    """Copy the golden bundle, overwrite the given files, seal it; return (directory, pin).

    New policies come with manifest ``rules`` that sign off every clause they cite.
    """

    def build(files: dict[str, str] | None = None) -> tuple[Path, str]:
        files = files or {}
        directory = tmp_path / "bundle"
        shutil.copytree(GOLDEN, directory)
        for name, text in files.items():
            (directory / name).write_text(text, encoding="utf-8")
        rules = {"rules": signed_rules(files[POLICIES])} if POLICIES in files else None
        return directory, seal_bundle(directory, PARAMETERS, rules)

    return build
