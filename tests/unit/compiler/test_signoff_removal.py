"""`clausewall signoff --remove` is signed (residual R1): a signed clause that
leaves the runbook blocks the build until a removal of exactly its sign-off, signed by an
inventory engineer's pinned key, retires it. A removal without a valid signature does not."""

import json
import shutil
from pathlib import Path

import pytest

from clausewall.cases.gate import compile_runbook
from clausewall.compiler.build import BuildError, remove_signoff
from clausewall.compiler.removals import REMOVALS_NAME

ROOT = Path(__file__).resolve().parents[3]
RUNBOOK = "policies/slopify-runbook.md"
WHEN = "2026-12-15T10:00:00Z"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    shutil.copytree(ROOT / "policies", tmp_path / "policies")
    runbook = tmp_path / RUNBOOK
    lines = runbook.read_text(encoding="utf-8").splitlines(keepends=True)
    runbook.write_text("".join(x for x in lines if "**P4**" not in x), encoding="utf-8")
    return tmp_path


def _orphaned(repo: Path) -> tuple[str, ...]:
    return compile_runbook(repo, repo / RUNBOOK, repo / "policies", repo / "out").orphaned


def _remove(repo: Path, engineer: str = "bob") -> None:
    remove_signoff(repo, repo / RUNBOOK, repo / "policies", "P4", engineer, WHEN)


def _removals(repo: Path) -> Path:
    return repo / "policies" / REMOVALS_NAME


def _edit(repo: Path, change: object) -> None:
    data = json.loads(_removals(repo).read_text(encoding="utf-8"))
    change(data["P4"])  # type: ignore[operator]
    _removals(repo).write_text(json.dumps(data), encoding="utf-8")


def test_a_signed_removal_retires_the_clause(repo: Path) -> None:
    assert _orphaned(repo) == ("P4",)
    _remove(repo)
    assert _orphaned(repo) == ()
    entry = json.loads(_removals(repo).read_text(encoding="utf-8"))["P4"]
    assert entry["removed_by"] == "bob" and entry["removed_at"] == WHEN


def test_a_hand_written_removal_leaves_the_build_refusing(repo: Path) -> None:
    _remove(repo)
    _edit(repo, lambda e: e["signature"].update(value="A" * 86 + "=="))
    assert _orphaned(repo) == ("P4",)


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e.update(removed_by="alice"),  # bob's signature, claimed as alice's
        lambda e: e.update(removed_at="2026-01-01T00:00:00Z"),  # the signed time edited
        lambda e: e.update(signoff_sha256="0" * 64),  # re-targeted at another sign-off
        lambda e: e["signature"].update(alg="rsa"),
        lambda e: e.update(removed_by="agent"),  # not an engineer
    ],
)
def test_an_edited_removal_does_not_verify(repo: Path, change: object) -> None:
    _remove(repo)
    _edit(repo, change)
    assert _orphaned(repo) == ("P4",)


def test_a_removal_of_another_signoff_does_not_count(repo: Path) -> None:
    _remove(repo)
    store = repo / "policies" / "signoff.json"
    data = json.loads(store.read_text(encoding="utf-8"))
    data["P4"]["signed_at"] = "2026-01-01T00:00:00Z"  # the retired sign-off swapped afterwards
    store.write_text(json.dumps(data), encoding="utf-8")
    assert _orphaned(repo) == ("P4",)


def test_a_malformed_removals_file_is_an_input_error(repo: Path) -> None:
    _removals(repo).write_text('{"P4": {"removed_by": "bob"}}', encoding="utf-8")
    with pytest.raises(BuildError, match="expected exactly"):
        _orphaned(repo)
    _removals(repo).write_text("[]", encoding="utf-8")
    with pytest.raises(BuildError, match="not a JSON object"):
        _orphaned(repo)


def test_remove_needs_keys(repo: Path) -> None:
    (repo / "policies" / "engineers.pub.yaml").unlink()
    with pytest.raises(BuildError):
        _remove(repo)
    assert not _removals(repo).exists()
