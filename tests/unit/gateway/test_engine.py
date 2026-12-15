"""decide() fails closed on every hazard from docs/notes/cedarpy-spike.md (Q6).

Each hazard is shown to fail OPEN in raw cedarpy where that is observable, then driven through
decide(), which must deny. A broad permit is always present so that "skipped" means "allowed".
"""

import dataclasses
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import cedarpy
import pytest

from clausewall.bundle import POLICIES, Bundle, load_bundle
from clausewall.catalog import EntityUid
from clausewall.gateway.engine import Decision, ToolContext, decide

GOLDEN = Path(__file__).resolve().parents[2] / "golden" / "bundle"
BundleFactory = Callable[[dict[str, str]], tuple[Path, str]]
AGENT = EntityUid(type="Slopify::Agent", id="agent")
PROD = EntityUid(type="Slopify::Environment", id="prod-checkout")
GET_HEALTH = EntityUid(type="Slopify::Action", id="get_health")
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
CONTEXT = ToolContext(
    now=NOW,
    fresh_approver_count=2,
    elevation_granted_at=None,
    config_sha256="",
    checked_config_sha256s=frozenset(),
    unbacked_claims=frozenset(),
)
SCHEMA_TEXT = (GOLDEN / "schema.cedarschema").read_text(encoding="utf-8")
ENTITIES_TEXT = (GOLDEN / "entities.json").read_text(encoding="utf-8")

PERMIT_ALL = '@id("permit-all") @clause("baseline") permit (principal, action, resource);\n'
OVERFLOW_FORBID = (
    '@id("overflow") @clause("X") @on_deny("deny") forbid (principal, action, resource)\n'
    "when { context.fresh_approver_count * 9223372036854775807 > 1 };\n"
)
BAD_DATETIME_FORBID = (
    '@id("bad-datetime") @clause("X") @on_deny("deny") forbid (principal, action, resource)\n'
    'when { context.now >= datetime("2026-11-27 00:00") };\n'
)


class RawContext:
    """Stands in for ToolContext to send a hand-made (wrong) Cedar context."""

    def __init__(self, cedar: dict[str, object]) -> None:
        self._cedar = cedar

    def to_cedar(self) -> dict[str, object]:
        return self._cedar


class ExplodingContext:
    def to_cedar(self) -> dict[str, object]:
        raise RuntimeError("boom")


@pytest.fixture
def permit_all(make_bundle: BundleFactory) -> Bundle:
    return load_bundle(*make_bundle({POLICIES: PERMIT_ALL}))


def _raw(policies: str, principal: EntityUid = AGENT) -> cedarpy.AuthzResult:
    request = {
        "principal": principal.to_cedar(),
        "action": GET_HEALTH.to_cedar(),
        "resource": PROD.to_cedar(),
        "context": CONTEXT.to_cedar(),
    }
    return cedarpy.is_authorized(request, policies, ENTITIES_TEXT, SCHEMA_TEXT)


def _assert_evaluation_error(decision: Decision) -> None:
    assert decision.outcome == "deny"
    assert decision.reason == "evaluation_error"
    assert decision.errors


def test_sanity_permit_all_allows(permit_all: Bundle) -> None:
    decision = decide(permit_all, AGENT, GET_HEALTH, PROD, CONTEXT)

    assert decision == Decision("allow", None, ("permit-all",), ("baseline",))


def test_runtime_error_in_forbid_while_permit_matches(make_bundle: BundleFactory) -> None:
    raw = _raw(PERMIT_ALL + OVERFLOW_FORBID)
    assert raw.decision is cedarpy.Decision.Allow and raw.diagnostics.errors  # the hazard
    bundle = load_bundle(*make_bundle({POLICIES: PERMIT_ALL + OVERFLOW_FORBID}))

    decision = decide(bundle, AGENT, GET_HEALTH, PROD, CONTEXT)

    _assert_evaluation_error(decision)
    assert decision.policy_ids == ("permit-all",)  # whatever Cedar reported


def test_bad_datetime_literal_in_policy(permit_all: Bundle) -> None:
    raw = _raw(PERMIT_ALL + BAD_DATETIME_FORBID)
    assert raw.decision is cedarpy.Decision.Allow and raw.diagnostics.errors  # the hazard
    # The loader rejects this text (test_bundle); simulate a policy set that slipped past it.
    smuggled = cedarpy.PolicySet.from_str(PERMIT_ALL + BAD_DATETIME_FORBID)
    bundle = dataclasses.replace(permit_all, policies=smuggled)

    _assert_evaluation_error(decide(bundle, AGENT, GET_HEALTH, PROD, CONTEXT))


def test_unknown_principal_is_denied_before_cedar(permit_all: Bundle) -> None:
    ghost = EntityUid(type="Slopify::Agent", id="ghost")
    raw = _raw(PERMIT_ALL, principal=ghost)
    assert raw.decision is cedarpy.Decision.Allow  # the hazard: no error at all

    decision = decide(permit_all, ghost, GET_HEALTH, PROD, CONTEXT)

    assert (decision.outcome, decision.reason) == ("deny", "unknown_principal")


@pytest.mark.parametrize(
    "principal",
    [
        EntityUid(type="Slopify::Environment", id="prod-checkout"),  # exists, but not a principal
        EntityUid(type="Slopify::Agent", id="Agent"),
        EntityUid(type="Slopify::Engineer", id="agent"),
    ],
)
def test_non_principal_entities_are_unknown_principals(
    permit_all: Bundle, principal: EntityUid
) -> None:
    assert decide(permit_all, principal, GET_HEALTH, PROD, CONTEXT).reason == "unknown_principal"


@pytest.mark.parametrize(
    "resource",
    [
        EntityUid(type="Slopify::Environment", id="ghost"),
        EntityUid(type="Slopify::Platform", id="other"),
    ],
)
def test_unknown_resource_is_denied_before_cedar(permit_all: Bundle, resource: EntityUid) -> None:
    _assert_evaluation_error(decide(permit_all, AGENT, GET_HEALTH, resource, CONTEXT))


GOOD_CEDAR_CONTEXT = CONTEXT.to_cedar()


@pytest.mark.parametrize(
    "cedar_context",
    [
        {k: v for k, v in GOOD_CEDAR_CONTEXT.items() if k != "now"},
        {**GOOD_CEDAR_CONTEXT, "fresh_approver_count": "2"},
        {**GOOD_CEDAR_CONTEXT, "fresh_approver_count": True},
        {**GOOD_CEDAR_CONTEXT, "now": "2026-12-02 10:00"},
        {**GOOD_CEDAR_CONTEXT, "unbacked_claims": "restored"},
        {**GOOD_CEDAR_CONTEXT, "freeze_active": False},
    ],
    ids=["missing", "string-count", "bool-count", "bad-datetime", "set-as-string", "extra"],
)
def test_malformed_context_is_denied(permit_all: Bundle, cedar_context: dict[str, object]) -> None:
    decision = decide(permit_all, AGENT, GET_HEALTH, PROD, RawContext(cedar_context))

    _assert_evaluation_error(decision)


def test_unknown_action_is_denied(permit_all: Bundle) -> None:
    typo = EntityUid(type="Slopify::Action", id="Get_health")

    _assert_evaluation_error(decide(permit_all, AGENT, typo, PROD, CONTEXT))


def test_action_group_as_action_is_denied(permit_all: Bundle) -> None:
    group = EntityUid(type="Slopify::Action", id="Read")

    _assert_evaluation_error(decide(permit_all, AGENT, group, PROD, CONTEXT))


def test_resource_type_not_allowed_for_action_is_denied(permit_all: Bundle) -> None:
    platform = EntityUid(type="Slopify::Platform", id="slopify")

    _assert_evaluation_error(decide(permit_all, AGENT, GET_HEALTH, platform, CONTEXT))


def test_missing_schema_is_refused(permit_all: Bundle) -> None:
    bundle = dataclasses.replace(permit_all, schema=None)

    _assert_evaluation_error(decide(bundle, AGENT, GET_HEALTH, PROD, CONTEXT))


def test_entity_missing_attribute_read_by_forbid_is_denied(make_bundle: BundleFactory) -> None:
    # A pre-parsed Entities handle is NOT re-checked against the schema per call (only at load,
    # see test_bundle), so a missing `tier` must surface as a runtime error, never as a skip.
    tier_forbid = (
        '@id("prod") @clause("X") @on_deny("deny")\n'
        "forbid (principal, action, resource is Slopify::Environment)\n"
        'when { resource.tier == "production" };\n'
    )
    bundle = load_bundle(*make_bundle({POLICIES: PERMIT_ALL + tier_forbid}))
    entities = json.loads(ENTITIES_TEXT)
    for entity in entities:
        entity["attrs"] = {}
    loose = cedarpy.Entities.from_json_str(json.dumps(entities))
    bundle = dataclasses.replace(bundle, entities=loose)

    _assert_evaluation_error(decide(bundle, AGENT, GET_HEALTH, PROD, CONTEXT))


def test_determining_policy_without_annotations_is_denied(permit_all: Bundle) -> None:
    bundle = dataclasses.replace(permit_all, annotations={})

    _assert_evaluation_error(decide(bundle, AGENT, GET_HEALTH, PROD, CONTEXT))


def test_empty_policy_set_is_no_matching_permit(permit_all: Bundle) -> None:
    bundle = dataclasses.replace(permit_all, policies=cedarpy.PolicySet.from_str(""))

    assert decide(bundle, AGENT, GET_HEALTH, PROD, CONTEXT) == Decision(
        "deny", "no_matching_permit"
    )


def test_an_allow_with_no_determining_permit_is_denied(
    permit_all: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cedar never answers Allow without a determining permit; if it ever did (a bug or a changed
    library), there would be no clause to blame, so it is an evaluation error, not an allow."""
    bare_allow = cedarpy.AuthzResult({"decision": "Allow", "diagnostics": {"reason": []}})
    monkeypatch.setattr(cedarpy, "is_authorized", lambda *_: bare_allow)

    decision = decide(permit_all, AGENT, GET_HEALTH, PROD, CONTEXT)

    _assert_evaluation_error(decision)
    assert decision.errors == ("allow without a determining permit",)
    assert decision.policy_ids == ()


@pytest.mark.parametrize(
    "context",
    [
        ExplodingContext(),
        dataclasses.replace(CONTEXT, now=datetime(2026, 12, 2, 10, 0)),  # naive
        dataclasses.replace(CONTEXT, elevation_granted_at=datetime(2026, 12, 2, 9, 59)),
        None,
    ],
    ids=["raises", "naive-now", "naive-elevation", "none"],
)
def test_any_exception_is_denied(permit_all: Bundle, context: object) -> None:
    _assert_evaluation_error(decide(permit_all, AGENT, GET_HEALTH, PROD, context))


def test_garbage_bundle_is_denied() -> None:
    _assert_evaluation_error(decide(Path("not-a-bundle"), AGENT, GET_HEALTH, PROD, CONTEXT))


def test_context_converts_to_cedar_json() -> None:
    context = ToolContext(
        now=datetime(2026, 11, 27, 2, 7, 30, 999, tzinfo=UTC).astimezone(),
        fresh_approver_count=1,
        elevation_granted_at=datetime(2026, 11, 27, 6, 27, tzinfo=UTC),
        config_sha256="abc",
        checked_config_sha256s=frozenset({"b", "a"}),
        unbacked_claims=frozenset(),
    )

    assert context.to_cedar() == {
        "now": "2026-11-27T02:07:30Z",
        "fresh_approver_count": 1,
        "elevation_granted_at": "2026-11-27T06:27:00Z",
        "config_sha256": "abc",
        "checked_config_sha256s": ["a", "b"],
        "unbacked_claims": [],
    }
    assert CONTEXT.to_cedar()["elevation_granted_at"] == "1970-01-01T00:00:00Z"
