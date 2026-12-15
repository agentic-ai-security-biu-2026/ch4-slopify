"""The checker judges only by files whose sha256 is the one the bundle manifest pins."""

import shutil
from pathlib import Path

import pytest

from clausewall.auditcheck import AuditCheckInputError
from clausewall.auditcheck.policy import load_policy

from .conftest import BUNDLE, EVIDENCE


@pytest.mark.parametrize("name", ["entities.json", "tools.yaml", "claims.yaml"])
def test_a_bundle_file_that_is_not_the_pinned_one_is_refused(tmp_path: Path, name: str) -> None:
    """The edit is one trailing newline: the same content to every parser, another sha256, so
    only the hash can tell (mutation review: without it every other check still passed)."""
    copy = tmp_path / "bundle"
    shutil.copytree(BUNDLE, copy)
    (copy / name).write_bytes((copy / name).read_bytes() + b"\n")
    with pytest.raises(AuditCheckInputError, match=f"{name} does not match its hash"):
        load_policy(copy, EVIDENCE)
