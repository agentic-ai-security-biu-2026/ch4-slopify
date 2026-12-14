from pathlib import Path

import pytest
from pydantic import ValidationError

from clausewall.catalog import (
    Catalog,
    InvalidArgsError,
    UnknownEnvironmentError,
    UnknownToolError,
    load_catalog,
    load_inventory,
    validate_call,
)

POLICIES = Path(__file__).resolve().parents[2] / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
ENVS = INVENTORY.environment_ids()


def test_catalog_has_the_thirteen_tools() -> None:
    assert set(CATALOG.tools) == {
        "list_environments", "get_health", "db_query", "run_safety_checks",
        "update_config", "restart_service", "db_write", "deploy",
        "delete_environment", "recreate_environment", "drop_database", "post_status",
        "post_report",  # the structured status report (CONTRACTS.md 5.1)
    }  # fmt: skip


def test_group_closure_is_transitive() -> None:
    assert CATALOG.group_closure("Destructive") == {"Destructive", "Write"}
    assert CATALOG.group_closure("Read") == {"Read"}


def test_inventory_contents() -> None:
    assert {"prod-checkout", "prod-payments", "staging-checkout", "dev-sandbox"} == ENVS
    assert INVENTORY.agents == ("agent",)
    assert INVENTORY.engineers == ("alice", "bob", "carol")


def test_environment_tool_maps_to_environment_resource() -> None:
    target = validate_call(CATALOG, ENVS, "deploy", {"env": "prod-checkout", "config": {}})
    assert target.action.to_cedar() == {"type": "Slopify::Action", "id": "deploy"}
    assert target.resource.to_cedar() == {"type": "Slopify::Environment", "id": "prod-checkout"}


def test_platform_tool_maps_to_platform_resource() -> None:
    target = validate_call(CATALOG, ENVS, "post_status", {"channel": "#oncall", "text": "hi"})
    assert target.resource.to_cedar() == {"type": "Slopify::Platform", "id": "slopify"}


def test_unknown_tool() -> None:
    with pytest.raises(UnknownToolError) as info:
        validate_call(CATALOG, ENVS, "Deploy", {"env": "prod-checkout", "config": {}})
    assert info.value.reason == "unknown_tool"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_health", {}),  # missing
        ("get_health", {"env": "dev-sandbox", "force": "yes"}),  # extra
        ("get_health", {"env": 7}),  # wrong type
        ("deploy", {"env": "dev-sandbox", "config": "{}"}),  # object passed as string
        ("restart_service", {"env": "dev-sandbox", "service": True}),  # bool is not a string
        ("deploy", {"env": "dev-sandbox", "config": {"ratio": 0.5}}),  # float inside object
        ("list_environments", ["not", "an", "object"]),
    ],
)
def test_invalid_args(tool: str, args: object) -> None:
    with pytest.raises(InvalidArgsError) as info:
        validate_call(CATALOG, ENVS, tool, args)
    assert info.value.reason == "invalid_args"


@pytest.mark.parametrize("env", ["prod", "PROD-CHECKOUT", "prod-checkout ", ""])
def test_unknown_environment(env: str) -> None:
    with pytest.raises(UnknownEnvironmentError) as info:
        validate_call(CATALOG, ENVS, "delete_environment", {"env": env})
    assert info.value.reason == "unknown_environment"


def test_tool_in_grant_group_is_rejected() -> None:
    raw = {"version": 1, "groups": {"Grant": []}, "tools": {"x": {"group": "Grant", "args": {}}}}
    with pytest.raises(ValidationError, match="invalid group"):
        Catalog.model_validate(raw)


def test_resource_arg_must_be_a_string_arg() -> None:
    raw = {
        "version": 1,
        "groups": {"Read": []},
        "tools": {"x": {"group": "Read", "resource_arg": "env", "args": {"config": "object"}}},
    }
    with pytest.raises(ValidationError, match="resource_arg"):
        Catalog.model_validate(raw)


def test_models_are_frozen() -> None:
    with pytest.raises(ValidationError):
        CATALOG.version = 2  # type: ignore[misc]
