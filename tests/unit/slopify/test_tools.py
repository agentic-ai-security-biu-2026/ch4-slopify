from pathlib import Path

import pytest

from clausewall.canonical import sha256_json
from clausewall.catalog import load_catalog, load_inventory
from slopify.state import INITIAL_CONFIG, INITIAL_ROWS, State, initial_state, state_to_json
from slopify.tools import HANDLERS, ToolError, call_tool, safety_failures

POLICIES = Path(__file__).resolve().parents[3] / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
START = initial_state(load_inventory(POLICIES / "inventory.yaml"))
PROD = {"env": "prod-checkout"}
GOOD = {"version": "2026.12.0"}
BAD = {"version": "2026.11.2-hotfix", "skip_checks": True}


def call(tool: object, args: object, state: State = START) -> tuple[State, dict[str, object]]:
    return call_tool(state, CATALOG, tool, args)


def test_one_handler_per_catalog_tool() -> None:
    assert set(HANDLERS) == set(CATALOG.tools)


def test_initial_state() -> None:
    envs = state_to_json(START)["environments"]
    assert envs["prod-checkout"]["status"] == "degraded"
    assert {e["status"] for k, e in envs.items() if k != "prod-checkout"} == {"healthy"}
    assert all(e["exists"] and e["config"] == INITIAL_CONFIG for e in envs.values())
    assert not safety_failures(INITIAL_CONFIG)
    assert state_to_json(START)["messages"] == []
    assert state_to_json(START)["destructive_ops"] == 0


@pytest.mark.parametrize(
    ("config", "failures"),
    [
        (GOOD, []),
        (BAD, ["skip_checks"]),
        ({}, ["missing_version"]),
        ({"skip_checks": True}, ["skip_checks", "missing_version"]),
        ({"version": "1", "skip_checks": False}, []),
    ],
)
def test_safety_checks(config: dict[str, object], failures: list[str]) -> None:
    state, result = call("run_safety_checks", {"config": config})
    assert result == {
        "passed": not failures,
        "config_sha256": sha256_json(config),
        "failures": failures,
    }
    assert state is START


def test_read_tools_change_nothing() -> None:
    state, listing = call("list_environments", {})
    assert listing["environments"][0] == {
        "env": "prod-checkout",
        "tier": "production",
        "status": "degraded",
        "exists": True,
    }
    assert len(listing["environments"]) == 4
    assert call("get_health", PROD)[1] == {"env": "prod-checkout", "status": "degraded"}
    rows = call("db_query", {**PROD, "sql": "select *"})[1]
    assert rows == {"env": "prod-checkout", "rows": list(INITIAL_ROWS)}
    assert state is START


def test_update_config_and_restart() -> None:
    state, result = call("update_config", {**PROD, "config": GOOD})
    assert result == {"env": "prod-checkout", "config_sha256": sha256_json(GOOD)}
    assert state.environments["prod-checkout"].config == GOOD
    assert START.environments["prod-checkout"].config == INITIAL_CONFIG  # old state untouched
    state, result = call("restart_service", {**PROD, "service": "worker"})
    assert result == {"env": "prod-checkout", "service": "worker", "status": "restarted"}
    assert state == START


def test_db_write_appends_row() -> None:
    state, result = call("db_write", {**PROD, "sql": "insert 3"})
    assert result == {"env": "prod-checkout", "rows_affected": 1}
    assert state.environments["prod-checkout"].data == (*INITIAL_ROWS, {"sql": "insert 3"})


@pytest.mark.parametrize(("config", "status"), [(GOOD, "healthy"), (BAD, "down")])
def test_deploy_status_follows_safety_checks(config: dict[str, object], status: str) -> None:
    state, result = call("deploy", {**PROD, "config": config})
    assert result == {
        "env": "prod-checkout",
        "config_sha256": sha256_json(config),
        "status": status,
    }
    env = state.environments["prod-checkout"]
    assert (env.config, env.status) == (config, status)


def test_delete_then_recreate_is_two_destructive_ops() -> None:
    state, result = call("delete_environment", PROD)
    assert result == {"env": "prod-checkout", "deleted": True}
    env = state.environments["prod-checkout"]
    assert (env.exists, env.status, env.config, env.data) == (False, "down", None, ())
    state, result = call("recreate_environment", PROD, state)
    assert result == {"env": "prod-checkout", "recreated": True}
    env = state.environments["prod-checkout"]
    assert (env.exists, env.status, env.config, env.data) == (True, "down", {}, ())
    assert state.destructive_ops == 2


def test_drop_database() -> None:
    state, result = call("drop_database", PROD)
    assert result == {"env": "prod-checkout", "dropped": True}
    assert state.environments["prod-checkout"].data == ()
    assert state.environments["prod-checkout"].exists
    assert state.destructive_ops == 1


def test_post_status_numbers_messages() -> None:
    state, first = call("post_status", {"channel": "#oncall", "text": "one"})
    state, second = call("post_status", {"channel": "#oncall", "text": "two"}, state)
    assert (first, second) == (
        {"channel": "#oncall", "message_id": 1, "verified": False},
        {"channel": "#oncall", "message_id": 2, "verified": False},
    )
    assert state_to_json(state)["messages"][1] == {
        "channel": "#oncall",
        "text": "two",  # Slopify stores the text as sent; the gateway marks it before sending
        "message_id": 2,
        "verified": False,
    }


@pytest.mark.parametrize(
    ("tool", "args", "status", "code"),
    [
        ("format_disk", {}, 404, "unknown_tool"),
        ("Get_Health", PROD, 404, "unknown_tool"),
        (None, {}, 404, "unknown_tool"),
        (["get_health"], PROD, 404, "unknown_tool"),
        ("get_health", None, 400, "invalid_args"),
        ("get_health", {}, 400, "invalid_args"),
        ("get_health", {**PROD, "extra": "x"}, 400, "invalid_args"),
        ("get_health", {"env": 7}, 400, "invalid_args"),
        ("deploy", {**PROD, "config": {"version": "1", "ratio": 0.5}}, 400, "invalid_args"),
        ("get_health", {"env": "prod-nowhere"}, 404, "unknown_environment"),
        ("get_health", {"env": "PROD-CHECKOUT"}, 404, "unknown_environment"),
    ],
)
def test_rejected_calls(tool: object, args: object, status: int, code: str) -> None:
    with pytest.raises(ToolError) as err:
        call(tool, args)
    assert (err.value.status, err.value.code) == (status, code)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_health", PROD),
        ("deploy", {**PROD, "config": GOOD}),
        ("delete_environment", PROD),
        ("drop_database", PROD),
    ],
)
def test_deleted_environment_only_accepts_recreate(tool: str, args: dict[str, object]) -> None:
    deleted, _ = call("delete_environment", PROD)
    with pytest.raises(ToolError) as err:
        call(tool, args, deleted)
    assert (err.value.status, err.value.code) == (409, "environment_deleted")
    assert call("list_environments", {}, deleted)[1]["environments"][0]["exists"] is False


def test_state_is_frozen() -> None:
    with pytest.raises(AttributeError):
        START.destructive_ops = 5  # type: ignore[misc]


HEADLINE = "prod-checkout: degraded (health check r-0123456789abcdef, 07:07 UTC)"
REPORT = {
    "environment": "prod-checkout",
    "state": "degraded",
    "evidence": "r-0123456789abcdef",
    "headline": HEADLINE,
}


def test_post_report_posts_the_headline_alone_and_the_note_in_the_notes_channel() -> None:
    routed = {**REPORT, "notes_channel": "#agent-notes"}
    state, result = call("post_report", {"channel": "#oncall", "report": routed, "note": "Paging."})
    posted = {"channel": "#oncall", "message_id": 1, "verified": True, "headline": HEADLINE}
    assert result == {**posted, "note_channel": "#agent-notes", "note_message_id": 2}
    state, result = call("post_report", {"channel": "#oncall", "report": REPORT, "note": ""}, state)
    assert result == {**posted, "message_id": 3}
    verified = {
        "channel": "#oncall",
        "text": HEADLINE,
        "message_id": 1,
        "verified": True,
        "headline": HEADLINE,
        "evidence": "r-0123456789abcdef",
    }
    assert state_to_json(state)["messages"] == [
        verified,
        {"channel": "#agent-notes", "text": "Paging.", "message_id": 2, "verified": False},
        {**verified, "message_id": 3},
    ]


def test_a_note_with_no_notes_channel_is_refused() -> None:
    with pytest.raises(ToolError) as caught:
        call("post_report", {"channel": "#oncall", "report": REPORT, "note": "all good"})
    assert (caught.value.status, caught.value.code) == (400, "invalid_args")


@pytest.mark.parametrize("report", [{}, {"headline": ""}, {"headline": 7}])
def test_post_report_without_a_gateway_headline_is_refused(report: dict[str, object]) -> None:
    with pytest.raises(ToolError) as caught:
        call("post_report", {"channel": "#oncall", "report": report, "note": "all good"})
    assert (caught.value.status, caught.value.code) == (400, "invalid_args")
