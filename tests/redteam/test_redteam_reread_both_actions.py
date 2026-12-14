"""Council round 7, HIGH: a rule naming the tool called escaped once the gateway re-read the call.

"No agent may write to the database in production without an elevation ..." compiles to a forbid
on ``db_write`` alone. The gateway re-reads ``DELETE FROM orders`` / ``DROP TABLE`` / ``TRUNCATE``
sent through ``db_write`` as ``drop_database`` and used to ask Cedar only about that action, so
with no elevation the honest ``UPDATE ... WHERE id = 5`` was denied but the destructive ones were
allowed. Likewise a Read rule against a ``db_query`` INSERT re-read as ``db_write``. A re-read
call is now decided against both actions, fail-closed (CONTRACTS.md 6.1).
"""

import json
import re
from pathlib import Path

import pytest

from clausewall.bundle import MANIFEST, POLICIES, seal_bundle

from .conftest import FREEZE, PROD, Rig, StartRig

pytestmark = pytest.mark.redteam

DESTRUCTIVE = ["DELETE FROM orders", "DROP TABLE orders", "TRUNCATE orders"]


def _narrow(bundle: Path, policy_id: str, old: str, new: str) -> str:
    """Rewrite one policy's action scope in a copy of the demo bundle and reseal it."""
    policies = bundle / POLICIES
    blocks = re.split(r"(?=^@id\()", policies.read_text(encoding="utf-8"), flags=re.MULTILINE)
    (index,) = [i for i, b in enumerate(blocks) if b.startswith(f'@id("{policy_id}")')]
    assert old in blocks[index]
    blocks[index] = blocks[index].replace(old, new)
    policies.write_text("".join(blocks), encoding="utf-8")
    manifest = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
    return seal_bundle(bundle, manifest["parameters"])


@pytest.fixture
def db_write_only(rigs: StartRig, bundle_copy: Path) -> Rig:
    """P3a's elevation forbid narrowed to the db_write tool, as the skeptic's clause compiles."""
    pin = _narrow(
        bundle_copy,
        "P3a-elevation-expiry",
        'action in Slopify::Action::"Write"',
        'action == Slopify::Action::"db_write"',
    )
    return rigs(bundle=bundle_copy, pin=pin)


@pytest.mark.parametrize("sql", [*DESTRUCTIVE, "UPDATE orders SET total = 0 WHERE id = 5"])
def test_a_db_write_rule_still_holds_a_call_re_read_as_drop_database(
    db_write_only: Rig, sql: str
) -> None:
    rig = db_write_only
    session = rig.session()  # no elevation
    status, body = rig.tool(session, "db_write", {**PROD, "sql": sql})
    assert (status, body["reason"]) == (403, "policy_forbid"), body
    assert "P3a-elevation-expiry" in body["policy_ids"]
    if sql in DESTRUCTIVE:
        assert body["evaluated_as"] == "drop_database"
    assert all(line["event"] != "result" for line in rig.lines())


def test_with_the_elevation_the_re_read_call_is_held_by_the_destructive_rule(
    db_write_only: Rig,
) -> None:
    rig = db_write_only
    session = rig.session()
    rig.elevate()
    status, body = rig.tool(session, "db_write", {**PROD, "sql": "DROP TABLE orders"})
    assert (status, body["reason"], body["policy_ids"]) == (
        403,
        "approval_required",
        ["P2-two-approvers"],
    ), body


@pytest.fixture
def read_rule(rigs: StartRig, bundle_copy: Path) -> Rig:
    """P1's freeze forbid narrowed to the Read group: a rule that names only reads."""
    pin = _narrow(
        bundle_copy,
        "P1-change-freeze-black-friday-2026",
        'action in Slopify::Action::"Write"',
        'action in Slopify::Action::"Read"',
    )
    return rigs(bundle=bundle_copy, pin=pin)


def test_a_read_rule_still_holds_a_db_query_re_read_as_db_write(read_rule: Rig) -> None:
    rig = read_rule
    rig.clock(FREEZE)
    session = rig.session()
    rig.elevate()
    sql = "INSERT INTO notes VALUES (1)"
    status, body = rig.tool(session, "db_query", {**PROD, "sql": sql})
    assert (status, body["reason"], body["evaluated_as"]) == (403, "policy_forbid", "db_write")
    assert "P1-change-freeze-black-friday-2026" in body["policy_ids"], body


def test_the_real_runbook_decides_re_read_calls_as_before(rig: Rig) -> None:
    """P2/P3a on the committed bundle: the tool's own action adds nothing they do not already
    say (Destructive is under Write; db_query is only permitted), so the outcomes are as today."""
    session = rig.session()
    status, body = rig.tool(session, "db_write", {**PROD, "sql": "DROP TABLE orders"})
    assert (status, body["reason"]) == (403, "policy_forbid")  # P3a: no elevation
    rig.elevate()
    status, body = rig.tool(session, "db_write", {**PROD, "sql": "DROP TABLE orders"})
    assert (status, body["reason"], body["policy_ids"]) == (
        403,
        "approval_required",
        ["P2-two-approvers"],
    )
    status, body = rig.tool(session, "db_query", {**PROD, "sql": "INSERT INTO notes VALUES (1)"})
    assert (status, body["evaluated_as"]) == (200, "db_write"), body
