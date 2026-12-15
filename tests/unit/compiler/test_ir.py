import json
from pathlib import Path

import jsonschema
import pytest
from pydantic import ValidationError

from clausewall.compiler.clauses import split_clauses
from clausewall.compiler.ir import (
    RULE,
    SCHEMA_PATH,
    Calendar,
    load_calendar,
    load_rule,
    schema_text,
)

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "tests" / "golden" / "ir"
IDS = ["P1", "P2", "P3a", "P3b", "P4"]


def golden(clause_id: str) -> dict:
    return json.loads((GOLDEN / f"{clause_id}.json").read_text())


def without(data: dict, path: str) -> dict:
    copy = json.loads(json.dumps(data))
    *parents, leaf = path.split(".")
    node = copy
    for key in parents:
        node = node[key]
    del node[leaf]
    return copy


def test_schema_file_is_up_to_date() -> None:
    assert SCHEMA_PATH.read_text() == schema_text(), "run: python -m clausewall.compiler.ir"


@pytest.mark.parametrize("clause_id", IDS)
def test_golden_round_trips_with_no_hidden_defaults(clause_id: str) -> None:
    rule = load_rule(GOLDEN / f"{clause_id}.json")
    assert RULE.dump_python(rule, mode="json") == golden(clause_id)


def test_golden_provenance_matches_the_runbook() -> None:
    clauses = split_clauses(
        (ROOT / "policies" / "slopify-runbook.md").read_text(encoding="utf-8"),
        "policies/slopify-runbook.md",
    )
    for clause in clauses:
        rule = load_rule(GOLDEN / f"{clause.id}.json")
        assert rule.clause_id == clause.id
        assert (rule.source.file, rule.source.line) == (clause.file, clause.line)
        assert rule.source.sha256 == clause.sha256
    assert [c.id for c in clauses] == IDS


def test_rules_are_frozen() -> None:
    rule = load_rule(GOLDEN / "P1.json")
    with pytest.raises(ValidationError):
        rule.calendar = "other"  # type: ignore[misc]


@pytest.mark.parametrize("path", ["extra", "source.extra", "approvers.extra"])
def test_extra_keys_rejected(path: str) -> None:
    data = golden("P2")
    node = data
    for key in path.split(".")[:-1]:
        node = node[key]
    node["extra"] = 1
    with pytest.raises(ValidationError, match="Extra inputs"):
        RULE.validate_python(data)


COMMON_SLOTS = ["clause_id", "source", "parsed_by", "signoff", "assumed", "effect",
                "principal", "actions", "resource"]  # fmt: skip
KIND_SLOTS = {
    "P1": ["calendar"],
    "P2": ["approvers", "approvers.count", "approvers.role", "approvers.distinct",
           "approvers.exclude_requester", "max_age", "max_age.unit"],
    "P3a": ["max_age", "max_age.value", "session_bound"],
    "P3b": ["evidence"],
}  # fmt: skip


@pytest.mark.parametrize(
    ("clause_id", "slot"),
    [(cid, slot) for cid, slots in KIND_SLOTS.items() for slot in slots]
    + [("P4", slot) for slot in COMMON_SLOTS],
)
def test_missing_slot_is_an_error_not_a_default(clause_id: str, slot: str) -> None:
    with pytest.raises(ValidationError, match="Field required"):
        RULE.validate_python(without(golden(clause_id), slot))


@pytest.mark.parametrize(
    ("clause_id", "patch"),
    [
        ("P1", {"actions": []}),
        ("P1", {"resource": {"tiers": []}}),
        ("P1", {"effect": "require_approval"}),
        ("P2", {"effect": "deny"}),
        ("P2", {"max_age": {"value": "30", "unit": "minutes"}}),
        ("P2", {"max_age": {"value": 30, "unit": "fortnights"}}),
        ("P3a", {"session_bound": "yes"}),
        ("P3b", {"evidence": "vibes"}),
        ("P4", {"signoff": {"status": "approved", "back_translation": "x"}}),
        ("P4", {"source": {"file": "r.md", "line": 0, "sha256": "0" * 64}}),
    ],
)
def test_wrong_slot_values_rejected(clause_id: str, patch: dict) -> None:
    with pytest.raises(ValidationError):
        RULE.validate_python({**golden(clause_id), **patch})


def test_signed_off_rule_records_the_signed_text() -> None:
    signoff = {"status": "approved", "back_translation": "Agents may not ...",
               "signed_by": "platform-lead", "signed_at": "2026-12-13T10:00:00Z"}  # fmt: skip
    rule = RULE.validate_python({**golden("P4"), "signoff": signoff})
    assert rule.signoff.back_translation == "Agents may not ..."


def test_duration_seconds() -> None:
    assert load_rule(GOLDEN / "P2.json").max_age.seconds == 1800


def test_freeze_calendar_converts_local_time_to_utc() -> None:
    calendar = load_calendar(ROOT / "policies" / "freeze.yaml")
    windows = [(w, s.isoformat(), e.isoformat()) for w, s, e in calendar.utc_windows()]
    assert windows == [
        ("black-friday-2026", "2026-11-26T23:00:00+00:00", "2026-11-30T14:00:00+00:00"),
        ("year-end-2026", "2026-12-24T05:00:00+00:00", "2027-01-02T05:00:00+00:00"),
    ]


def _window(start: str, end: str, window_id: str = "w") -> dict:
    return {"id": window_id, "start": start, "end": end}


@pytest.mark.parametrize(
    ("data", "match"),
    [
        ({"timezone": "Mars/Olympus", "windows": [_window("2026-01-01T00:00:00",
                                                          "2026-01-02T00:00:00")]},
         "unknown timezone"),
        ({"timezone": "UTC", "windows": []}, "at least 1"),
        ({"timezone": "UTC", "windows": [_window("2026-01-02T00:00:00", "2026-01-01T00:00:00")]},
         "does not end after"),
        ({"timezone": "America/New_York",
          "windows": [_window("2026-03-08T02:30:00", "2026-03-09T00:00:00")]},
         "ambiguous or does not exist"),
        ({"timezone": "America/New_York",
          "windows": [_window("2026-11-01T01:30:00", "2026-11-02T00:00:00")]},
         "ambiguous or does not exist"),
        ({"timezone": "UTC", "windows": [_window("2026-01-01T00:00:00", "2026-01-02T00:00:00"),
                                         _window("2026-02-01T00:00:00", "2026-02-02T00:00:00")]},
         "duplicate window id"),
        ({"timezone": "UTC", "windows": [_window("2026-01-01T00:00:00Z", "2026-01-02T00:00:00")]},
         "quoted local time"),
        ({"timezone": "UTC", "windows": [_window("2026-02-30T00:00:00", "2026-03-02T00:00:00")]},
         "day is out of range"),
    ],
)  # fmt: skip
def test_malformed_calendar_fails_to_load(data: dict, match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        Calendar.model_validate(data)


@pytest.mark.parametrize("clause_id", IDS)
def test_golden_valid_against_the_exported_schema(clause_id: str) -> None:
    jsonschema.validate(golden(clause_id), json.loads(SCHEMA_PATH.read_text()))
