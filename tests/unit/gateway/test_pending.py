"""What an engineer is shown about a held request: bounded, escaped, from the gateway's records."""

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

from clausewall.bundle import Bundle
from clausewall.canonical import sha256_json, utc_text
from clausewall.catalog import PLATFORM, EntityUid
from clausewall.gateway.engine import Decision
from clausewall.gateway.pending import (
    HEAD_CHARS,
    MAX_ARGS_CHARS,
    TAIL_CHARS,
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
    text, omitted = args_preview({"sql": "\x1b[2J‮evil", "env": "prod-checkout"})

    assert (text, omitted) == ('{"env":"prod-checkout","sql":"\\u001b[2J\\u202eevil"}', 0)
    assert text.isascii() and text.isprintable()


def test_args_up_to_the_limit_are_shown_whole() -> None:
    args = {"sql": "x" * (MAX_ARGS_CHARS - len('{"sql":""}'))}
    text, omitted = args_preview(args)

    assert (len(text), omitted) == (MAX_ARGS_CHARS, 0)


def test_long_args_show_head_and_tail_and_say_how_much_is_omitted() -> None:
    """Red-team finding: args were cut at 400 characters, so a padded CTE pushed the DELETE out
    of the approver's view. Now nothing is cut silently: head, an explicit marker with the
    count, and the tail, where a statement's end (its WHERE, or its lack) stands."""
    sql = "WITH pad AS (SELECT '" + "x" * 10_000 + "') DELETE FROM orders"
    full = json.dumps({"sql": sql}, separators=(",", ":"))
    text, omitted = args_preview({"sql": sql})

    assert omitted == len(full) - HEAD_CHARS - TAIL_CHARS
    assert text == full[:HEAD_CHARS] + f"...({omitted} chars omitted)..." + full[-TAIL_CHARS:]
    assert text.endswith('DELETE FROM orders"}')


def test_a_held_sql_call_says_what_it_is_evaluated_as_and_why() -> None:
    sql = "WITH pad AS (SELECT '" + "x" * 10_000 + "') DELETE FROM orders"
    args = {"env": "prod-checkout", "sql": sql}
    held = held_call(
        AGENT, "db_write", PROD, args, TIERS, HOLD, NOW, "drop_database", "DELETE with no WHERE"
    )
    record = held_record("r1", Pending(held))

    assert (record["tool"], record["evaluated_as"], record["evaluated_because"]) == (
        "db_write",
        "drop_database",
        "DELETE with no WHERE",
    )
    assert record["args_truncated"] is True
    assert record["args_omitted_chars"] == held.args_omitted_chars > 0
    assert record["args_sha256"] == sha256_json(args)  # the full args, not what is shown


def test_a_call_evaluated_as_itself_has_no_evaluated_as() -> None:
    held = held_call(
        AGENT, "db_write", PROD, {"env": "e", "sql": "x"}, TIERS, HOLD, NOW, "db_write"
    )

    assert (held.evaluated_as, held.evaluated_because) == (None, None)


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


# The red-team repro: padding on both sides of a DELETE with no WHERE, so the cut view ends in
# what looks like a read.
PAD = "x" * 1500
PADDED_DELETE = (
    f"WITH a AS (SELECT '{PAD}' AS note), d AS (DELETE FROM orders RETURNING 1), "
    f"z AS (SELECT '{PAD}') SELECT note FROM a"
)


def test_the_full_record_shows_the_whole_args_and_says_nothing_is_cut() -> None:
    """Red-team finding: the approver saw a cut SQL that read like a SELECT. ``full`` gives the
    whole canonical args, so the DELETE is on screen."""
    args = {"env": "prod-checkout", "sql": PADDED_DELETE}
    held = held_call(
        AGENT, "db_write", PROD, args, TIERS, HOLD, NOW, "drop_database", "DELETE with no WHERE"
    )
    cut = held_record("r1", Pending(held))
    whole = held_record("r1", Pending(held), full=True)

    assert cut["args_truncated"] is True and "DELETE FROM orders" not in str(cut["args"])
    assert (whole["args_truncated"], whole["args_omitted_chars"]) == (False, 0)
    assert whole["args"] == json.dumps(args, sort_keys=True, separators=(",", ":"))
    assert "DELETE FROM orders" in str(whole["args"])
    assert whole["args_sha256"] == cut["args_sha256"] == sha256_json(args)
    assert (whole["evaluated_as"], whole["evaluated_because"]) == (
        "drop_database",
        "DELETE with no WHERE",
    )


def test_the_whole_args_are_kept_apart_only_when_cut() -> None:
    short = held_call(AGENT, "delete_environment", PROD, {"env": "prod-checkout"}, TIERS, HOLD, NOW)
    assert (short.args_truncated, short.args_full) == (False, "")
    assert held_record("r1", Pending(short), full=True)["args"] == short.args
    long_sql = {"env": "prod-checkout", "sql": "SELECT 1 " + "x" * 3000}
    cut = held_call(AGENT, "db_query", PROD, long_sql, TIERS, HOLD, NOW)
    assert cut.args_truncated and json.loads(cut.args_full) == long_sql
