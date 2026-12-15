"""load_bundle / seal_bundle: integrity, annotation rules and schema checks (CONTRACTS.md 7, 8)."""

import dataclasses
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from clausewall.bundle import (
    ENTITIES,
    MANIFEST,
    POLICIES,
    SCHEMA,
    STATEMENTS,
    TOOLS,
    Bundle,
    BundleError,
    PolicyAnnotations,
    load_bundle,
    seal_bundle,
)
from clausewall.canonical import sha256_json
from clausewall.catalog import EntityUid
from clausewall.cli import main

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "tests" / "golden" / "bundle"
BundleFactory = Callable[[dict[str, str]], tuple[Path, str]]

PERMIT = '@id("p") @clause("baseline") permit (principal, action, resource);\n'
GOLDEN_SCHEMA = (GOLDEN / SCHEMA).read_text(encoding="utf-8")
GOLDEN_ENTITIES = json.loads((GOLDEN / ENTITIES).read_text(encoding="utf-8"))


def _manifest(directory: Path) -> dict[str, object]:
    return json.loads((directory / MANIFEST).read_text(encoding="utf-8"))


def _write_manifest(directory: Path, manifest: dict[str, object]) -> str:
    (directory / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return sha256_json(manifest)


def _entities(extra: list[dict[str, object]]) -> str:
    return json.dumps(GOLDEN_ENTITIES + extra)


# ---- golden bundle and seal round trip ----


def test_golden_manifest_matches_golden_files(golden_bundle: Bundle) -> None:
    assert golden_bundle.sha256 == sha256_json(_manifest(GOLDEN))
    assert (GOLDEN / TOOLS).read_bytes() == (ROOT / "policies" / "tools.yaml").read_bytes()


def test_golden_manifest_is_exactly_what_seal_writes(make_bundle: BundleFactory) -> None:
    directory, pin = make_bundle({})

    assert pin == sha256_json(_manifest(GOLDEN))
    assert (directory / MANIFEST).read_bytes() == (GOLDEN / MANIFEST).read_bytes()


def test_golden_bundle_exposes_its_facts(golden_bundle: Bundle) -> None:
    assert golden_bundle.parameters == {"approval_max_age_seconds": 1800}
    assert golden_bundle.environment_ids == {
        "prod-checkout",
        "prod-payments",
        "staging-checkout",
        "dev-sandbox",
    }
    assert golden_bundle.principals == {
        EntityUid(type="Slopify::Agent", id="agent"),
        *(EntityUid(type="Slopify::Engineer", id=name) for name in ("alice", "bob", "carol")),
    }
    assert set(golden_bundle.catalog.tools) >= {"deploy", "recreate_environment", "post_status"}
    assert golden_bundle.annotations["P2-two-approvers"] == PolicyAnnotations(
        clause="P2", on_deny="require_approval"
    )
    assert golden_bundle.annotations["B-agent-read"] == PolicyAnnotations("baseline", None)
    assert set(golden_bundle.policies.to_pst().static_policies) == set(golden_bundle.annotations)


def test_bundle_is_immutable(golden_bundle: Bundle) -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        golden_bundle.sha256 = "0" * 64  # type: ignore[misc]
    with pytest.raises(TypeError):
        golden_bundle.parameters["approval_max_age_seconds"] = 1  # type: ignore[index]


def test_seal_round_trip(make_bundle: BundleFactory) -> None:
    directory, pin = make_bundle({POLICIES: PERMIT})

    bundle = load_bundle(directory, pin)

    assert bundle.sha256 == pin
    assert set(bundle.annotations) == {"p"}
    assert seal_bundle(directory, {"approval_max_age_seconds": 1800}) == pin


def test_extra_manifest_keys_are_covered_by_the_pin(make_bundle: BundleFactory) -> None:
    directory, old_pin = make_bundle({})
    new_pin = _write_manifest(directory, {**_manifest(directory), "sources": {"x": "y"}})

    with pytest.raises(BundleError, match="does not match the pin"):
        load_bundle(directory, old_pin)
    assert load_bundle(directory, new_pin).sha256 == new_pin


@pytest.mark.parametrize(
    "parameters",
    [
        {},
        {"approval_max_age_seconds": 0},
        {"approval_max_age_seconds": True},
        {"approval_max_age_seconds": 1800.0},
        {"approval_max_age_seconds": 60, "x": 0.5},
    ],
)
def test_seal_rejects_bad_parameters(tmp_path: Path, parameters: dict[str, object]) -> None:
    with pytest.raises(BundleError):
        seal_bundle(tmp_path, parameters)


def test_seal_rejects_missing_file(make_bundle: BundleFactory) -> None:
    directory, _ = make_bundle({})
    (directory / TOOLS).unlink()

    with pytest.raises(BundleError, match=r"tools\.yaml"):
        seal_bundle(directory, {"approval_max_age_seconds": 1800})


# ---- integrity ----


def test_tampered_file(make_bundle: BundleFactory) -> None:
    directory, pin = make_bundle({})
    with (directory / POLICIES).open("a", encoding="utf-8") as policies:
        policies.write(PERMIT)

    with pytest.raises(BundleError, match=r"policies\.cedar: hash does not match"):
        load_bundle(directory, pin)


def test_tampered_manifest(make_bundle: BundleFactory) -> None:
    directory, pin = make_bundle({})
    _write_manifest(
        directory, {**_manifest(directory), "parameters": {"approval_max_age_seconds": 86400}}
    )

    with pytest.raises(BundleError, match="does not match the pin"):
        load_bundle(directory, pin)


def test_wrong_pin() -> None:
    with pytest.raises(BundleError, match="does not match the pin"):
        load_bundle(GOLDEN, "0" * 64)


@pytest.mark.parametrize("pin", [None, ""])
def test_missing_pin(pin: str | None) -> None:
    with pytest.raises(BundleError, match="missing bundle_sha256 pin"):
        load_bundle(GOLDEN, pin)


@pytest.mark.parametrize("name", [TOOLS, MANIFEST])
def test_missing_file(make_bundle: BundleFactory, name: str) -> None:
    directory, pin = make_bundle({})
    (directory / name).unlink()

    with pytest.raises(BundleError, match=name):
        load_bundle(directory, pin)


@pytest.mark.parametrize(
    "edit",
    [
        lambda m: {**m, "files": {k: v for k, v in m["files"].items() if k != TOOLS}},
        lambda m: {**m, "files": {**m["files"], "extra.txt": "0" * 64}},
        lambda m: {**m, "version": 2},
        lambda m: {k: v for k, v in m.items() if k != "parameters"},
        lambda m: [m],
    ],
    ids=["file-missing", "file-extra", "version", "no-parameters", "not-object"],
)
def test_malformed_manifest_even_when_pinned(
    make_bundle: BundleFactory, edit: Callable[[dict[str, object]], object]
) -> None:
    directory, _ = make_bundle({})
    manifest = edit(_manifest(directory))
    (directory / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(BundleError):
        load_bundle(directory, sha256_json(manifest))


def test_float_in_manifest(make_bundle: BundleFactory) -> None:
    directory, _ = make_bundle({})
    (directory / MANIFEST).write_text('{"version": 1.0}', encoding="utf-8")

    with pytest.raises(BundleError, match="float"):
        load_bundle(directory, "0" * 64)


# ---- policies: annotations, templates, validation ----

FORBID = '@id("f") @clause("P1") @on_deny("deny") forbid (principal, action, resource);\n'


@pytest.mark.parametrize(
    ("policies", "message"),
    [
        (PERMIT + PERMIT, "duplicate @id 'p'"),
        ('@clause("baseline") permit (principal, action, resource);', "missing or empty @id"),
        ('@id("") @clause("x") permit (principal, action, resource);', "missing or empty @id"),
        ('@id("p") permit (principal, action, resource);', "'p': missing or empty @clause"),
        (FORBID.replace('@on_deny("deny") ', ""), "'f': @on_deny must be"),
        (FORBID.replace('"deny"', '"warn"'), "'f': @on_deny must be"),
        (FORBID.replace('"deny"', '"Deny"'), "'f': @on_deny must be"),
        ('@id("t") @clause("x") permit (principal == ?principal, action, resource);', "templates"),
        ("", "no policies"),
        ("// only a comment\n", "no policies"),
        ("permit (principal action, resource);", "ValueError"),
        (
            '@id("f") @clause("x") @on_deny("deny") forbid (principal, action, resource '
            'is Slopify::Environment) when { resource.teir == "production" };',
            "schema validation failed",
        ),
        (
            '@id("f") @clause("x") @on_deny("deny") forbid (principal, action, resource) '
            'when { context.now >= datetime("2026-11-27 00:00") };',
            "schema validation failed",
        ),
        (
            '@id("f") @clause("x") @on_deny("deny") '
            'forbid (principal, action == Slopify::Action::"Deploy-prod", resource);',
            "schema validation failed",
        ),
    ],
    ids=[
        "duplicate-id",
        "missing-id",
        "empty-id",
        "missing-clause",
        "forbid-without-on-deny",
        "invalid-on-deny",
        "on-deny-wrong-case",
        "template",
        "empty",
        "comment-only",
        "malformed",
        "misspelled-attribute",
        "bad-datetime-literal",
        "unknown-action",
    ],
)
def test_invalid_policies(make_bundle: BundleFactory, policies: str, message: str) -> None:
    directory, pin = make_bundle({POLICIES: policies})

    with pytest.raises(BundleError, match=message):
        load_bundle(directory, pin)


def test_on_deny_on_a_permit_is_ignored(make_bundle: BundleFactory) -> None:
    policies = PERMIT.replace('@clause("baseline")', '@clause("baseline") @on_deny("deny")')

    bundle = load_bundle(*make_bundle({POLICIES: policies}))

    assert bundle.annotations["p"].on_deny is None


# ---- sign-off: runbook policies and the manifest's rules match one to one ----

P1_ID = "P1-change-freeze-black-friday-2026"
GOLDEN_POLICIES = (GOLDEN / POLICIES).read_text(encoding="utf-8")


def _rules(edit: Callable[[dict[str, Any]], object]) -> Callable[[dict[str, Any]], object]:
    """A manifest edit that applies ``edit`` to a copy of the ``rules`` section."""
    return lambda m: {**m, "rules": edit(json.loads(json.dumps(m["rules"])))}


def _set(rules: dict[str, Any], path: str, value: object) -> dict[str, Any]:
    *keys, last = path.split(".")
    target = rules
    for key in keys:
        target = target[key]
    target[last] = value
    return rules


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda m: {k: v for k, v in m.items() if k != "rules"}, "no rules"),
        (_rules(lambda r: {k: v for k, v in r.items() if k != "P1"}), f"'{P1_ID}': not listed"),
        (
            _rules(lambda r: _set(r, "P2.policies", ["P2-two-approvers"])),
            "not listed under rule P2",
        ),
        (
            _rules(lambda r: _set(r, "P1.policies", [*r["P1"]["policies"], "P1-gone"])),
            r"not in the bundle: \['P1-gone'\]",
        ),
        (_rules(lambda r: {**r, "P1": r["P2"], "P2": r["P1"]}), "not listed under rule P1"),
        (_rules(lambda r: _set(r, "P4.signoff.status", "unsigned")), "P4: sign-off is 'unsigned'"),
        (_rules(lambda r: _set(r, "P4.signoff.status", "rejected")), "P4: sign-off is 'rejected'"),
        (_rules(lambda r: _set(r, "P4.signoff", {})), "ValidationError"),
        (_rules(lambda r: _set(r, "P4.policies", "P4-no-false-success")), "ValidationError"),
        (lambda m: {**m, "rules": []}, "ValidationError"),
    ],
    ids=[
        "no-rules",
        "clause-not-listed",
        "policy-id-not-listed",
        "listed-id-missing",
        "listed-under-another-clause",
        "unsigned",
        "rejected",
        "no-status",
        "policies-not-a-list",
        "rules-not-an-object",
    ],
)
def test_signoff_mismatch_is_refused_even_when_pinned(
    make_bundle: BundleFactory, edit: Callable[[dict[str, Any]], object], message: str
) -> None:
    directory, _ = make_bundle({})
    pin = _write_manifest(directory, edit(_manifest(directory)))

    with pytest.raises(BundleError, match=message):
        load_bundle(directory, pin)


def test_hand_added_policy_is_refused(make_bundle: BundleFactory) -> None:
    directory, _ = make_bundle({})
    with (directory / POLICIES).open("a", encoding="utf-8") as policies:
        policies.write(FORBID.replace('"f"', '"P1-extra"'))
    pin = seal_bundle(directory, {"approval_max_age_seconds": 1800})  # resealed, rules kept

    with pytest.raises(BundleError, match="'P1-extra': not listed under rule P1"):
        load_bundle(directory, pin)


@pytest.mark.parametrize(
    ("policies", "message"),
    [
        (
            PERMIT.replace('"baseline"', '"P1"').replace('"p"', '"q"'),
            "permit 'q': only @clause('baseline') may permit",
        ),
        (
            FORBID.replace("resource);", "resource) when { context has now };"),
            "forbid 'f': `has` in a forbid condition",
        ),
        (
            FORBID.replace("resource);", "resource) unless { !(principal has tier) };"),
            "forbid 'f': `has` in a forbid condition",
        ),
    ],
    ids=["permit-not-baseline", "has-in-when", "has-in-unless"],
)
def test_policy_shapes_the_compiler_never_emits(
    make_bundle: BundleFactory, policies: str, message: str
) -> None:
    with pytest.raises(BundleError, match=re.escape(message)):
        load_bundle(*make_bundle({POLICIES: PERMIT + policies}))


def test_has_in_a_baseline_permit_is_allowed(make_bundle: BundleFactory) -> None:
    permit = PERMIT.replace("resource);", "resource) when { context has now };")

    assert set(load_bundle(*make_bundle({POLICIES: permit})).annotations) == {"p"}


def test_unexpected_file_in_the_bundle(make_bundle: BundleFactory) -> None:
    directory, pin = make_bundle({})
    (directory / "cases.json").write_text("[]", encoding="utf-8")

    with pytest.raises(BundleError, match=r"unexpected files in the bundle: \['cases.json'\]"):
        load_bundle(directory, pin)


def test_reseal_keeps_rules_and_sources(make_bundle: BundleFactory) -> None:
    directory, _ = make_bundle({})
    _write_manifest(directory, {**_manifest(directory), "sources": {"x": "y"}})

    seal_bundle(directory, {"approval_max_age_seconds": 60})

    manifest = _manifest(directory)
    assert manifest["sources"] == {"x": "y"} and manifest["rules"] == _manifest(GOLDEN)["rules"]
    assert manifest["parameters"] == {"approval_max_age_seconds": 60}


def test_golden_rules_are_hand_written_and_signed() -> None:
    rules = _manifest(GOLDEN)["rules"]

    assert {r["parsed_by"] for r in rules.values()} == {"manual"}
    assert {r["signoff"]["signed_by"] for r in rules.values()} == {"carol"}
    assert sorted(i for r in rules.values() for i in r["policies"]) == sorted(
        re.findall(r'@id\("(P[^"]*)"\)', GOLDEN_POLICIES)
    )


# ---- schema, entities, catalog ----


def test_schema_with_optional_attribute(make_bundle: BundleFactory) -> None:
    schema = GOLDEN_SCHEMA.replace("tier: String", "tier?: String")

    with pytest.raises(BundleError, match="optional attribute"):
        load_bundle(*make_bundle({POLICIES: PERMIT, SCHEMA: schema}))


def test_optional_context_attribute(make_bundle: BundleFactory) -> None:
    schema = GOLDEN_SCHEMA.replace("config_sha256: String", "config_sha256 ? : String")

    with pytest.raises(BundleError, match="optional attribute"):
        load_bundle(*make_bundle({POLICIES: PERMIT, SCHEMA: schema}))


@pytest.mark.parametrize(
    ("entities", "message"),
    [
        (
            _entities(
                [{"uid": {"type": "Slopify::Action", "id": "deploy"}, "attrs": {}, "parents": []}]
            ),
            "action entities",
        ),
        (_entities([GOLDEN_ENTITIES[0]]), "duplicate uids"),
        (json.dumps([{**e, "attrs": {}} for e in GOLDEN_ENTITIES]), "ValueError"),
        (
            _entities([{"uid": {"type": "Slopify::Robot", "id": "r"}, "attrs": {}, "parents": []}]),
            "ValueError",
        ),
        ('{"uid": 1}', "must be a list"),
    ],
    ids=["action-entity", "duplicate", "missing-tier", "unknown-type", "not-a-list"],
)
def test_invalid_entities(make_bundle: BundleFactory, entities: str, message: str) -> None:
    with pytest.raises(BundleError, match=message):
        load_bundle(*make_bundle({ENTITIES: entities}))


def test_invalid_catalog(make_bundle: BundleFactory) -> None:
    tools = (GOLDEN / TOOLS).read_text(encoding="utf-8").replace("group: Deploy", "group: Grant")

    with pytest.raises(BundleError, match="invalid group"):
        load_bundle(*make_bundle({TOOLS: tools}))


# ---- approved writes (statements.yaml) ----

APPROVED = "version: 1\nstatements:\n  cart: {sql: DELETE FROM carts WHERE cart_id = 1}\n"


def test_approved_statements_are_read_from_the_pinned_bundle(make_bundle: BundleFactory) -> None:
    directory, pin = make_bundle({STATEMENTS: APPROVED})
    assert list(load_bundle(directory, pin).catalog.statements) == ["cart"]
    (directory / STATEMENTS).write_text(APPROVED.replace("= 1", "= 2"), encoding="utf-8")
    with pytest.raises(BundleError, match="hash does not match"):
        load_bundle(directory, pin)


def test_invalid_statements(make_bundle: BundleFactory) -> None:
    text = APPROVED.replace(" WHERE cart_id = 1", "")
    with pytest.raises(BundleError, match="needs a WHERE"):
        load_bundle(*make_bundle({STATEMENTS: text}))


# ---- CLI ----


def test_cli_seal_then_verify(
    make_bundle: BundleFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    directory, _ = make_bundle({})

    assert main(["bundle", "seal", str(directory)]) == 0
    pin = capsys.readouterr().out.strip()
    assert main(["bundle", "verify", str(directory), "--sha256", pin]) == 0
    assert capsys.readouterr().out.startswith(f"bundle ok: {pin}")
    assert main(["bundle", "verify", str(directory), "--sha256", "0" * 64]) == 1
    assert "bundle invalid" in capsys.readouterr().err
