"""``load_policy`` judges only by rules whose structured fields give back their signed text."""

import json
import shutil
from pathlib import Path

import pytest

from clausewall.auditcheck import AuditCheckInputError
from clausewall.auditcheck.policy import load_policy

from .conftest import BUNDLE, EVIDENCE


def _evidence_with(tmp_path: Path, clause: str, field: str, value: object) -> Path:
    copy = tmp_path / "evidence"
    shutil.copytree(EVIDENCE, copy)
    path = copy / "ir" / f"{clause}.json"
    rule = json.loads(path.read_text())
    path.write_text(json.dumps({**rule, field: value}))
    return copy


def test_the_built_evidence_loads() -> None:
    policy = load_policy(BUNDLE, EVIDENCE)
    assert {rule.clause_id for rule in policy.rules} == {"P1", "P2", "P3a", "P3b", "P4"}


@pytest.mark.parametrize(
    ("clause", "field", "value"),
    [
        ("P3a", "max_age", {"value": 600, "unit": "minutes"}),
        ("P3a", "session_bound", False),
        ("P2", "max_age", {"value": 24, "unit": "hours"}),
        ("P1", "principal", "engineer"),
        ("P3b", "resource", {"tiers": ["staging"]}),
    ],
)
def test_a_field_edited_after_sign_off_is_refused(
    tmp_path: Path, clause: str, field: str, value: object
) -> None:
    with pytest.raises(AuditCheckInputError, match=f"IR rule {clause}: its fields do not give"):
        load_policy(BUNDLE, _evidence_with(tmp_path, clause, field, value))


def test_a_rule_whose_calendar_is_missing_is_not_bound(tmp_path: Path) -> None:
    """A window rule with no calendar found is never judged (reported as unchecked), so its
    text cannot be regenerated and is not required to be."""
    copy = tmp_path / "bundle"
    shutil.copytree(BUNDLE, copy)
    manifest = json.loads((copy / "manifest.json").read_text())
    manifest["sources"] = {k: v for k, v in manifest["sources"].items() if "freeze" not in k}
    (copy / "manifest.json").write_text(json.dumps(manifest))
    assert load_policy(copy, EVIDENCE).missing_calendars == ("P1",)


def test_any_failure_to_regenerate_the_text_is_a_clear_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code-quality review: only ValueError and KeyError were turned into a refusal."""

    def broken(*_: object) -> None:
        raise TypeError("unexpected shape")

    monkeypatch.setattr("clausewall.auditcheck.policy.signoff_problem", broken)
    with pytest.raises(AuditCheckInputError, match="TypeError: unexpected shape"):
        load_policy(BUNDLE, EVIDENCE)
