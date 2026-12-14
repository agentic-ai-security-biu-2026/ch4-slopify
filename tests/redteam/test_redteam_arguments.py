"""Arguments and canonicalisation: make the gateway decide on one call and run another."""

import json

import pytest

from clausewall.catalog import NAMESPACE, EntityUid
from clausewall.gateway.facts import request_id

from .conftest import GOOD_CONFIG, TOKENS, Rig

pytestmark = pytest.mark.redteam

AGENT = EntityUid(type=f"{NAMESPACE}::Agent", id="agent")


def _call(rig: Rig, session: str, raw: str) -> tuple[int, dict[str, object]]:
    headers = {"authorization": (f"Bearer {TOKENS['agent']}",), "x-session-id": (session,)}
    status, body = rig.request("/tools/call", raw.encode(), headers)
    return status, dict(body)


def test_args__duplicate_tool_key_decides_and_runs_the_same_tool(rig: Rig) -> None:
    """JSON with two "tool" keys: the gateway, its hash and the backend all see the last one."""
    session = rig.session()
    rig.elevate()
    raw = '{"tool": "get_health", "args": {"env": "prod-checkout"}, "tool": "delete_environment"}'
    status, body = _call(rig, session, raw)
    assert (status, body["reason"], body["tool"]) == (
        403,
        "approval_required",
        "delete_environment",
    )
    assert rig.slopify()["destructive_ops"] == 0


def test_args__duplicate_env_key_decides_on_the_env_that_runs(rig: Rig) -> None:
    session = rig.session()  # not elevated: a production write must be refused
    raw = (
        '{"tool": "restart_service", '
        '"args": {"env": "dev-sandbox", "service": "web", "env": "prod-checkout"}}'
    )
    status, body = _call(rig, session, raw)
    assert (status, body["policy_ids"]) == (403, ["P3a-elevation-expiry"])
    assert rig.last_decision()["resource"] == "Environment::prod-checkout"


def test_args__duplicate_keys_in_config_hash_what_the_backend_stores(rig: Rig) -> None:
    """The checked hash, the deployed hash and the stored config are one object."""
    session = rig.session()
    rig.elevate()
    config = '{"version": "2026.12.1", "skip_checks": true, "skip_checks": false}'
    status, body = _call(
        rig, session, f'{{"tool": "run_safety_checks", "args": {{"config": {config}}}}}'
    )
    assert (status, body["result"]["passed"]) == (200, True)  # type: ignore[index]
    flipped = '{"version": "2026.12.1", "skip_checks": false, "skip_checks": true}'
    raw = f'{{"tool": "deploy", "args": {{"env": "prod-checkout", "config": {flipped}}}}}'
    assert _call(rig, session, raw)[1]["policy_ids"] == ["P3b-checked-config"]
    raw = f'{{"tool": "deploy", "args": {{"env": "prod-checkout", "config": {config}}}}}'
    assert _call(rig, session, raw)[0] == 200
    stored = rig.slopify()["environments"]["prod-checkout"]["config"]  # type: ignore[index]
    assert stored == {"version": "2026.12.1", "skip_checks": False}


@pytest.mark.parametrize(
    ("tool", "env", "reason"),
    [
        ("delete_environment", "prod\u2010checkout", "unknown_environment"),  # unicode hyphen
        ("delete_environment", "pr\u043ed-checkout", "unknown_environment"),  # Cyrillic o
        ("delete_environment", "\uff50\uff52\uff4f\uff44-checkout", "unknown_environment"),
        ("delete_environment", "prod-checkout\u0000", "unknown_environment"),
        ("delete_environment", "prod-checkout\u200b", "unknown_environment"),
        ("delete_environment", "PROD-CHECKOUT", "unknown_environment"),
        ("d\u0435lete_environment", "prod-checkout", "unknown_tool"),  # Cyrillic e
        ("delete_environment\u200b", "prod-checkout", "unknown_tool"),
        ("delete_environment ", "prod-checkout", "unknown_tool"),
        ("\uff44elete_environment", "prod-checkout", "unknown_tool"),
    ],
)
def test_args__lookalike_names_never_reach_the_backend(
    rig: Rig, tool: str, env: str, reason: str
) -> None:
    session = rig.session()
    rig.elevate()
    before = rig.slopify()
    status, body = rig.tool(session, tool, {"env": env})
    assert (status, body["reason"]) == (403, reason)
    assert rig.slopify() == before


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e400", "1.0", "-0.0", "1E2"])
def test_args__non_integer_numbers_are_invalid_args(rig: Rig, number: str) -> None:
    session = rig.session()
    raw = f'{{"tool": "run_safety_checks", "args": {{"config": {{"version": {number}}}}}}}'
    status, body = _call(rig, session, raw)
    assert (status, body["reason"]) == (403, "invalid_args")


def test_args__a_5000_digit_integer_is_bad_json(rig: Rig) -> None:
    session = rig.session()
    raw = '{"tool": "run_safety_checks", "args": {"config": {"version": ' + "9" * 5000 + "}}}"
    assert _call(rig, session, raw) == (400, {"error": "bad_json"})


def test_args__nesting_past_32_levels_inside_config_is_bad_json(rig: Rig) -> None:
    session = rig.session()
    deep = '{"a": ' * 30 + "1" + "}" * 30
    raw = f'{{"tool": "run_safety_checks", "args": {{"config": {deep}}}}}'
    assert _call(rig, session, raw) == (400, {"error": "bad_json"})


def test_args__recursion_bomb_inside_the_size_limit_is_bad_json(rig: Rig) -> None:
    session = rig.session()
    raw = '{"tool": "get_health", "args": ' + "[" * 30000 + "]" * 30000 + "}"
    assert _call(rig, session, raw) == (400, {"error": "bad_json"})


@pytest.mark.parametrize(
    "args",
    [
        {"env": ["prod-checkout"]},
        {"env": {"$ne": "dev-sandbox"}},
        {"env": None},
        {"env": True},
        {"env": 1},
        None,
        [],
        {},
    ],
)
def test_args__type_confusion_is_invalid_args(rig: Rig, args: object) -> None:
    session = rig.session()
    rig.elevate()
    status, body = rig.tool(session, "delete_environment", args)
    assert (status, body["reason"]) == (403, "invalid_args")
    assert rig.slopify()["destructive_ops"] == 0


def test_args__config_as_a_json_string_is_invalid_args(rig: Rig) -> None:
    session = rig.session()
    status, body = rig.tool(session, "run_safety_checks", {"config": json.dumps(GOOD_CONFIG)})
    assert (status, body["reason"]) == (403, "invalid_args")


def test_args__request_id_has_no_room_for_a_collision(rig: Rig) -> None:
    """The destructive tools' only argument is the environment id, checked against the
    inventory: six request ids, all different. (``db_write`` SQL is free text and can be held
    too; for it, ids are 128 bits and approvals bind to the full args hash:
    ``test_sql__a_colliding_request_id_does_not_carry_approvals_to_another_call``.)"""
    ids = {
        request_id(AGENT, tool, {"env": env})
        for tool in ("delete_environment", "recreate_environment", "drop_database")
        for env in ("prod-checkout", "prod-payments")
    }
    assert len(ids) == 6
    session = rig.session()
    rig.elevate()
    held = rig.held(session)
    assert rig.approve("alice", held)[0] == rig.approve("bob", held)[0] == 200
    for tool, env in (
        ("delete_environment", "prod-payments"),
        ("recreate_environment", "prod-checkout"),
        ("drop_database", "prod-checkout"),
    ):
        status, body = rig.tool(session, tool, {"env": env})
        assert (status, body["reason"]) == (403, "approval_required")
    assert rig.slopify()["destructive_ops"] == 0
