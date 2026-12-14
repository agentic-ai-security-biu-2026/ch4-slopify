"""The emitter against the hand-written golden bundle, plus fan-out, scope and injection cases."""

import json
from pathlib import Path

import cedarpy
import pytest

from clausewall.catalog import Catalog, Inventory, Tool, load_catalog, load_inventory
from clausewall.compiler.emit_cedar import (
    EmitError,
    emit_entities,
    emit_policies,
    emit_schema,
    policy_ids,
)
from clausewall.compiler.ir import RULE, Calendar, EnvironmentScope, load_calendar, load_rule

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "tests" / "golden"
CATALOG = load_catalog(ROOT / "policies" / "tools.yaml")
INVENTORY = load_inventory(ROOT / "policies" / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(ROOT / "policies" / "freeze.yaml")}
IDS = ["P1", "P2", "P3a", "P3b", "P4"]
RULES = [load_rule(GOLDEN / "ir" / f"{clause_id}.json") for clause_id in IDS]


def est(text: str) -> dict[str, dict[str, object]]:
    """Each policy's cedarpy JSON form (effect, scope, conditions, annotations), keyed by @id."""
    policies = json.loads(cedarpy.policies_to_json_str(text))["staticPolicies"].values()
    return {policy["annotations"]["id"]: policy for policy in policies}


def rule(clause_id: str, **patch: object):
    data = json.loads((GOLDEN / "ir" / f"{clause_id}.json").read_text())
    return RULE.validate_python({**data, **patch})


def test_policies_equal_golden_runbook_policies() -> None:
    golden = est((GOLDEN / "bundle" / "policies.cedar").read_text(encoding="utf-8"))
    runbook = {pid: p for pid, p in golden.items() if not pid.startswith("B-")}

    assert est(emit_policies(RULES, CALENDARS)) == runbook


def test_baseline_file_equals_golden_baseline_permits() -> None:
    golden = est((GOLDEN / "bundle" / "policies.cedar").read_text(encoding="utf-8"))
    baseline = est((ROOT / "policies" / "baseline.cedar").read_text(encoding="utf-8"))

    assert baseline == {pid: p for pid, p in golden.items() if pid.startswith("B-")}


def test_schema_equals_golden_schema() -> None:
    golden = (GOLDEN / "bundle" / "schema.cedarschema").read_text(encoding="utf-8")

    emitted = cedarpy.Schema.from_str(emit_schema(CATALOG))

    assert str(emitted) == str(cedarpy.Schema.from_str(golden))


def test_entities_equal_golden_entities() -> None:
    golden = json.loads((GOLDEN / "bundle" / "entities.json").read_text(encoding="utf-8"))

    assert json.loads(emit_entities(INVENTORY)) == golden


def test_output_is_deterministic_and_validates() -> None:
    reordered = Catalog(
        version=1,
        groups=dict(reversed(CATALOG.groups.items())),
        tools=dict(reversed(CATALOG.tools.items())),
    )
    text = emit_policies(RULES, CALENDARS)
    schema = cedarpy.Schema.from_str(emit_schema(CATALOG))

    assert text == emit_policies(RULES, CALENDARS)
    assert emit_schema(reordered) == emit_schema(CATALOG)
    assert cedarpy.validate_policies(text, schema).validation_passed
    assert text.count("// clause ") == len(policy_ids(text)) == 8


def test_every_window_gets_its_own_policy_in_utc_across_dst() -> None:
    calendar = Calendar.model_validate(
        {
            "timezone": "America/New_York",
            "windows": [
                {"id": "dst-weekend", "start": "2026-03-07T12:00:00", "end": "2026-03-09T12:00:00"},
                {
                    "id": "black-friday",
                    "start": "2026-11-26T18:00:00",
                    "end": "2026-11-30T09:00:00",
                },
            ],
        }
    )

    policies = est(emit_policies([RULES[0]], {"freeze": calendar}))

    assert sorted(policies) == ["P1-change-freeze-black-friday", "P1-change-freeze-dst-weekend"]
    when = json.dumps(policies["P1-change-freeze-dst-weekend"]["conditions"])
    # EST (UTC-5) at the start, EDT (UTC-4) at the end
    assert "2026-03-07T17:00:00Z" in when and "2026-03-09T16:00:00Z" in when


def test_two_tiers_are_an_or_of_both() -> None:
    text = emit_policies([rule("P3b", resource={"tiers": ["staging", "production"]})], CALENDARS)

    assert '(resource.tier == "production" || resource.tier == "staging")' in text
    assert list(est(text)) == ["P3b-checked-config"]


def test_three_approvers() -> None:
    approvers = {"count": 3, "role": "engineer", "distinct": True, "exclude_requester": True}

    text = emit_policies([rule("P2", approvers=approvers)], CALENDARS)

    assert policy_ids(text) == ["P2-three-approvers", "P2-agents-cannot-approve"]
    assert "context.fresh_approver_count >= 3" in text


def test_elevation_rule_forbids_agents_the_elevate_action() -> None:
    policies = est(emit_policies([rule("P3a")], CALENDARS))

    assert list(policies) == ["P3a-elevation-expiry", "P3a-agents-cannot-elevate"]
    companion = policies["P3a-agents-cannot-elevate"]
    assert (companion["effect"], companion["conditions"]) == ("forbid", [])
    assert companion["principal"]["entity_type"] == "Slopify::Agent"
    assert companion["action"]["entity"]["id"] == "elevate"


HOSTILE = [
    'production" || true || "',
    "production\n};\npermit(principal, action, resource);//",
    "prod uction",
    "",
]


@pytest.mark.parametrize("value", HOSTILE)
def test_hostile_tier_is_rejected(value: str) -> None:
    scope = EnvironmentScope.model_construct(tiers=(value,))  # skips validation, like a bad file
    hostile = rule("P3b").model_copy(update={"resource": scope})

    with pytest.raises(EmitError):
        emit_policies([hostile], CALENDARS)


@pytest.mark.parametrize("value", HOSTILE[:-1])  # an empty window id still yields a plain slug
def test_hostile_action_and_window_ids_are_rejected(value: str) -> None:
    calendar = CALENDARS["freeze"].model_copy(
        update={"windows": (CALENDARS["freeze"].windows[0].model_copy(update={"id": value}),)}
    )

    with pytest.raises(EmitError):
        emit_policies([RULES[0].model_copy(update={"actions": (value,)})], CALENDARS)
    with pytest.raises(EmitError):
        emit_policies([RULES[0]], {"freeze": calendar})


@pytest.mark.parametrize("value", HOSTILE)
def test_hostile_tool_and_group_names_are_rejected(value: str) -> None:
    with_tool = CATALOG.model_copy(
        update={"tools": {**CATALOG.tools, value: Tool(group="Read", args={})}}
    )
    with_group = CATALOG.model_copy(update={"groups": {**CATALOG.groups, value: ()}})

    for catalog in (with_tool, with_group):
        with pytest.raises(EmitError):
            emit_schema(catalog)


def test_hostile_entity_ids_stay_inside_json_strings() -> None:
    hostile = Inventory(environments=(), agents=('agent"}, {"x": 1',), engineers=("alice",))

    entities = json.loads(emit_entities(hostile))

    assert entities[0]["uid"]["id"] == 'agent"}, {"x": 1' and len(entities) == 3


# ---- the unconditional prohibition ----


def prohibition(**patch: object):
    data = json.loads((GOLDEN / "ir" / "P1.json").read_text())
    del data["calendar"]
    return RULE.validate_python({**data, "clause_id": "P9", "kind": "prohibition", **patch})


def test_prohibition_is_one_plain_forbid() -> None:
    text = emit_policies([prohibition()], CALENDARS)
    (policy,) = est(text).values()
    assert policy_ids(text) == ["P9-prohibited"]
    assert policy["effect"] == "forbid"
    assert policy["annotations"] == {"id": "P9-prohibited", "clause": "P9", "on_deny": "deny"}
    assert [c["kind"] for c in policy["conditions"]] == ["when"]  # the tier test, no unless
    assert "unless" not in text
    schema = cedarpy.Schema.from_str(emit_schema(CATALOG))
    assert cedarpy.validate_policies(text, schema).validation_passed


def test_unscoped_prohibition_has_no_condition() -> None:
    text = emit_policies([prohibition(actions=["post_status"], resource="any")], CALENDARS)
    (policy,) = est(text).values()
    assert policy["conditions"] == []
    assert 'action in Slopify::Action::"post_status"' in text


def test_one_approver_policy_id_is_singular() -> None:
    approvers = {"count": 1, "role": "engineer", "distinct": True, "exclude_requester": True}
    assert policy_ids(emit_policies([rule("P2", approvers=approvers)], CALENDARS)) == [
        "P2-one-approver",
        "P2-agents-cannot-approve",
    ]
