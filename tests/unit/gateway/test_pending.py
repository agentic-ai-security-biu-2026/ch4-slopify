"""What an engineer is shown about a held request: bounded, escaped, from the gateway's records."""

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

from clausewall.bundle import Bundle
from clausewall.canonical import utc_text
from clausewall.catalog import PLATFORM, EntityUid
from clausewall.gateway.engine import Decision
from clausewall.gateway.pending import (
    MAX_ARGS_CHARS,
    args_preview,
    held_call,
    held_record,
    read_tiers,
)
from clausewall.gateway.state import Approval, Pending

from .conftest import GOLDEN

AGENT = EntityUid(type="Slopify::Agent", id="agent")
ALICE = EntityUid(type="Slopify::Engineer", id="alice")
PROD = EntityUid(type="Slopify::Environment", id="prod-checkout")
NOW = datetime(2026, 12, 1, 15, 1, tzinfo=UTC)
HOLD = Decision("require_approval", "approval_required", ("P2-two-approvers",), ("P2",))
TIERS = {"prod-checkout": "production"}


def test_args_are_ascii_canonical_json() -> None:
    text, cut = args_preview({"sql": "\x1b[2J‮evil", "env": "prod-checkout"})

    assert (text, cut) == ('{"env":"prod-checkout","sql":"\\u001b[2J\\u202eevil"}', False)
    assert text.isascii() and text.isprintable()


def test_long_args_are_cut_and_say_so() -> None:
    text, cut = args_preview({"sql": "x" * 10_000})

    assert cut and len(text) == MAX_ARGS_CHARS and text.endswith("...")


def test_held_record_is_what_the_gateway_validated() -> None:
    held = held_call(AGENT, "delete_environment", PROD, {"env": "prod-checkout"}, TIERS, HOLD, NOW)
    record = held_record("r1", Pending(held, (Approval(ALICE, NOW), Approval(ALICE, NOW))))

    assert record["environment"] == "prod-checkout"
    assert (record["tier"], record["held_at"], record["approved_by"]) == (
        "production",
        "2026-12-01T15:01:00Z",
        ["alice"],  # one engineer twice is one key, shown once
    )


def test_held_record_shows_when_each_engineer_last_approved() -> None:
    held = held_call(AGENT, "delete_environment", PROD, {"env": "prod-checkout"}, TIERS, HOLD, NOW)
    later = NOW + timedelta(minutes=40)
    record = held_record("r1", Pending(held, (Approval(ALICE, later), Approval(ALICE, NOW))))

    # the engineer reading the queue can see how old each key is: the policy counts fresh ones only
    assert record["approved_at"] == {"alice": utc_text(later)}
    assert (record["policy_ids"], record["clauses"]) == (["P2-two-approvers"], ["P2"])


def test_platform_calls_have_no_environment_or_tier() -> None:
    held = held_call(
        AGENT, "post_status", PLATFORM, {"channel": "c", "text": "t"}, TIERS, HOLD, NOW
    )
    record = held_record("r1", Pending(held))

    assert (record["resource"], record["environment"], record["tier"]) == (
        "Platform::slopify",
        None,
        None,
    )


def test_tiers_come_only_from_the_verified_bundle(golden_bundle: Bundle, tmp_path: Path) -> None:
    assert read_tiers(GOLDEN, golden_bundle)["prod-checkout"] == "production"
    assert read_tiers(GOLDEN, None) == {}
    copy = tmp_path / "bundle"
    shutil.copytree(GOLDEN, copy)
    entities = json.loads((copy / "entities.json").read_text())
    for entity in entities:
        if entity["uid"]["id"] == "prod-checkout":
            entity["attrs"]["tier"] = "development"
    (copy / "entities.json").write_text(json.dumps(entities))
    assert read_tiers(copy, golden_bundle) == {}  # changed since load: shown as unknown
