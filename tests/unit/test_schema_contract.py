"""The golden Cedar schema and entities agree with policies/tools.yaml and inventory.yaml."""

import json
import re
from pathlib import Path

import cedarpy
import pytest

from clausewall.catalog import EntityUid, load_catalog, load_inventory, validate_call

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "tests" / "golden" / "bundle"
SCHEMA_TEXT = (BUNDLE / "schema.cedarschema").read_text(encoding="utf-8")
ENTITIES = json.loads((BUNDLE / "entities.json").read_text(encoding="utf-8"))
CATALOG = load_catalog(ROOT / "policies" / "tools.yaml")
INVENTORY = load_inventory(ROOT / "policies" / "inventory.yaml")
GATEWAY_ONLY = {"approve", "elevate"}

CONTEXT = {
    "now": "2026-11-27T07:07:00Z",
    "fresh_approver_count": 0,
    "elevation_granted_at": "1970-01-01T00:00:00Z",
    "config_sha256": "",
    "checked_config_sha256s": [],
    "unbacked_claims": [],
}
AGENT = {"type": "Slopify::Agent", "id": "agent"}
PLATFORM = {"type": "Slopify::Platform", "id": "slopify"}
ENV = {"type": "Slopify::Environment", "id": "prod-checkout"}
SAMPLE_ARGS = {"string": "prod-checkout", "object": {"version": "1"}}

_ACTION_LINE = re.compile(r'^\s*action "([^"]+)"(?: in \[([^\]]*)\])?', re.MULTILINE)
_PARENT = re.compile(r'Action::"([^"]+)"')


def _schema_actions() -> dict[str, set[str]]:
    """Action name -> direct parents, read from cedarpy's canonical schema rendering."""
    schema = cedarpy.Schema.from_str(SCHEMA_TEXT)
    actions = {m[1]: set(_PARENT.findall(m[2] or "")) for m in _ACTION_LINE.finditer(str(schema))}
    declared = int(re.search(r"(\d+) actions", repr(schema))[1])
    assert len(actions) == declared, "schema rendering parse missed an action"
    return actions


def _decide(action: str, resource: dict[str, str], policy: str) -> cedarpy.Decision:
    request = {
        "principal": AGENT,
        "action": {"type": "Slopify::Action", "id": action},
        "resource": resource,
        "context": CONTEXT,
    }
    return cedarpy.is_authorized(request, policy, ENTITIES, SCHEMA_TEXT).decision


def _resource_for(tool: str) -> dict[str, str]:
    spec = CATALOG.tools[tool]
    args = {name: SAMPLE_ARGS[kind] for name, kind in spec.args.items()}
    envs = INVENTORY.environment_ids()
    return validate_call(CATALOG, envs, tool, args).resource.to_cedar()


def test_inline_policy_validates_against_schema() -> None:
    policy = """
    @id("t-freeze") forbid(principal is Slopify::Agent, action in Slopify::Action::"Write",
                           resource is Slopify::Environment)
      when { resource.tier == "production" && context.now >= datetime("2026-11-26T23:00:00Z")
             && !context.checked_config_sha256s.contains(context.config_sha256)
             && context.fresh_approver_count < 2
             && context.elevation_granted_at < context.now && context.unbacked_claims.isEmpty() };
    """
    result = cedarpy.validate_policies(policy, SCHEMA_TEXT)
    assert result.validation_passed, result.errors


def test_inline_policy_with_misspelled_context_fails_validation() -> None:
    policy = "forbid(principal, action, resource) when { context.freeze_active };"
    assert not cedarpy.validate_policies(policy, SCHEMA_TEXT).validation_passed


def test_schema_tool_actions_equal_catalog_tools() -> None:
    actions = _schema_actions()
    tools = actions.keys() - CATALOG.groups.keys() - GATEWAY_ONLY
    assert tools == CATALOG.tools.keys()


def test_schema_groups_and_hierarchy_equal_catalog() -> None:
    actions = _schema_actions()
    for group, parents in CATALOG.groups.items():
        assert actions[group] == set(parents), group
    for tool, spec in CATALOG.tools.items():
        assert actions[tool] == {spec.group}, tool
    for name in GATEWAY_ONLY:
        assert actions[name] == {"Grant"}, name


@pytest.mark.parametrize("tool", sorted(CATALOG.tools))
def test_cedar_group_membership_matches_catalog(tool: str) -> None:
    expected = CATALOG.group_closure(CATALOG.tools[tool].group)
    resource = _resource_for(tool)
    for group in CATALOG.groups:
        policy = f'@id("g") permit(principal, action in Slopify::Action::"{group}", resource);'
        allowed = _decide(tool, resource, policy) is cedarpy.Decision.Allow
        assert allowed == (group in expected), (tool, group)


@pytest.mark.parametrize("tool", sorted(CATALOG.tools))
def test_applies_to_resource_type_matches_catalog(tool: str) -> None:
    policy = '@id("all") permit(principal, action, resource);'
    right = _resource_for(tool)
    wrong = PLATFORM if right["type"] == "Slopify::Environment" else ENV
    assert _decide(tool, right, policy) is cedarpy.Decision.Allow
    assert _decide(tool, wrong, policy) is cedarpy.Decision.NoDecision


@pytest.mark.parametrize("action", sorted(GATEWAY_ONLY))
def test_gateway_only_actions_are_in_grant(action: str) -> None:
    policy = '@id("g") permit(principal, action in Slopify::Action::"Grant", resource);'
    assert _decide(action, PLATFORM, policy) is cedarpy.Decision.Allow


def _entity_index() -> dict[tuple[str, str], dict[str, object]]:
    return {(e["uid"]["type"], e["uid"]["id"]): e["attrs"] for e in ENTITIES}


def test_entities_match_inventory_exactly() -> None:
    expected = (
        {EntityUid(type="Slopify::Environment", id=env.id) for env in INVENTORY.environments}
        | {EntityUid(type="Slopify::Agent", id=a) for a in INVENTORY.agents}
        | {EntityUid(type="Slopify::Engineer", id=e) for e in INVENTORY.engineers}
        | {EntityUid(type="Slopify::Platform", id="slopify")}
    )
    assert {EntityUid(type=t, id=i) for t, i in _entity_index()} == expected


def test_environment_tiers_match_inventory() -> None:
    index = _entity_index()
    for env in INVENTORY.environments:
        assert index[("Slopify::Environment", env.id)] == {"tier": env.tier}


def test_no_action_entities_listed() -> None:
    # With a schema, listing action entities makes cedarpy reject the entity set (NoDecision).
    assert not [e for e in ENTITIES if e["uid"]["type"] == "Slopify::Action"]
