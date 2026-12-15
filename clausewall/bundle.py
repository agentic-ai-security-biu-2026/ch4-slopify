"""Load, verify and seal a policy bundle (docs/CONTRACTS.md sections 7 and 8).

``load_bundle`` is all-or-nothing: every file is hashed, the manifest is checked against the pin,
and everything is parsed and validated once from the verified bytes. Every runbook policy must be
listed under its clause in the manifest's ``rules``, and every rule there must be signed off.
Any problem raises ``BundleError``; there is no partially loaded bundle.

The claims table (``claims.yaml``, rule P4) is in a bundle exactly when one of its policies reads
``context.unbacked_claims``: a policy on claims with no table, or a table no policy uses, is
refused. A bundle without claims rules (the guide examples) carries no table and needs none.

The approved writes (``statements.yaml``) are optional: a bundle without them approves no write, so
every ``db_write`` is evaluated as ``drop_database``.
"""

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Literal, get_args

import cedarpy
from pydantic import BaseModel, TypeAdapter

from clausewall.canonical import CanonicalJsonError, canonical_json, sha256_hex, sha256_json
from clausewall.catalog import NAMESPACE, Catalog, EntityUid, parse_catalog
from clausewall.claim_table import (
    CLAIMS_FACT,
    CLAIMS_FILE,
    ClaimTable,
    ClaimTableError,
    load_claim_table,
    reads_claims_fact,
)
from clausewall.signing import MANIFEST_KEY, EngineerKeys, SigningError, keys_from_manifest
from clausewall.sql_statements import STATEMENTS_FILE

MANIFEST = "manifest.json"
POLICIES = "policies.cedar"
SCHEMA = "schema.cedarschema"
ENTITIES = "entities.json"
TOOLS = "tools.yaml"
CLAIMS = CLAIMS_FILE
STATEMENTS = STATEMENTS_FILE
BUNDLE_FILES = (POLICIES, SCHEMA, ENTITIES, TOOLS)  # always present
OPTIONAL_FILES = (CLAIMS, STATEMENTS)
MANIFEST_VERSION = 1
BASELINE_CLAUSE = "baseline"  # permits reviewed as code, not compiled from the runbook

OnDeny = Literal["deny", "require_approval"]
PRINCIPAL_TYPES = frozenset({f"{NAMESPACE}::Agent", f"{NAMESPACE}::Engineer"})
ENVIRONMENT_TYPE = f"{NAMESPACE}::Environment"
ENGINEER_TYPE = f"{NAMESPACE}::Engineer"
ACTION_TYPE = f"{NAMESPACE}::Action"
_OPTIONAL_ATTRIBUTE = re.compile(r"\?\s*:")


class BundleError(ValueError):
    """The bundle is invalid; the gateway must deny every request with ``bundle_invalid``."""


class _Signoff(BaseModel):
    status: str


class _Rule(BaseModel):
    """The part of a manifest ``rules`` entry the loader checks; other keys are for people."""

    policies: tuple[str, ...]
    signoff: _Signoff


_RULES = TypeAdapter(dict[str, _Rule])


@dataclass(frozen=True)
class PolicyAnnotations:
    clause: str
    on_deny: OnDeny | None  # None for permits


@dataclass(frozen=True)
class Bundle:
    """A verified, pre-parsed bundle. Only ``load_bundle`` should build one."""

    sha256: str
    parameters: Mapping[str, object]
    policies: cedarpy.PolicySet  # keyed by @id, so Cedar reports our ids
    annotations: Mapping[str, PolicyAnnotations]
    schema: cedarpy.Schema
    entities: cedarpy.Entities
    entity_uids: frozenset[EntityUid]
    principals: frozenset[EntityUid]
    environment_ids: frozenset[str]
    catalog: Catalog
    claims: ClaimTable | None  # rule P4's table; None when no policy reads unbacked_claims
    # the engineers' pinned Ed25519 public keys (manifest ``engineer_keys``); None: the manifest
    # has none, and no approval can be verified, so none counts (clausewall.signing)
    engineer_keys: EngineerKeys | None = None


def load_bundle(directory: Path, expected_sha256: str | None) -> Bundle:
    """Verify and parse the bundle in ``directory`` against the pinned ``bundle_sha256``."""
    try:
        return _load(Path(directory), expected_sha256)
    except BundleError:
        raise
    except Exception as exc:  # any parse/IO failure means the bundle is invalid
        raise BundleError(f"{type(exc).__name__}: {exc}") from exc


def seal_bundle(
    directory: Path, parameters: Mapping[str, object], metadata: Mapping[str, object] | None = None
) -> str:
    """(Re)write ``manifest.json`` for the bundle files in ``directory``; return bundle_sha256.

    Keys other than version, parameters and files (``rules``, ``sources``) are kept from the
    manifest already there, updated by ``metadata``; resealing never drops a sign-off.
    """
    directory = Path(directory)
    manifest = {
        **_kept_keys(directory),
        **(metadata or {}),
        "version": MANIFEST_VERSION,
        "parameters": _check_parameters(dict(parameters)),
        "files": {name: sha256_hex(_read(directory, name)) for name in _present(directory)},
    }
    text = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    temporary = directory / f".{MANIFEST}.tmp"
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, directory / MANIFEST)
    return sha256_json(manifest)


def _present(directory: Path) -> tuple[str, ...]:
    """The bundle files in ``directory``: the required ones and any optional one there."""
    return (*BUNDLE_FILES, *(name for name in OPTIONAL_FILES if (directory / name).exists()))


def _kept_keys(directory: Path) -> dict[str, object]:
    if not (directory / MANIFEST).exists():
        return {}
    try:
        old = json.loads(_read(directory, MANIFEST))
    except ValueError as exc:
        raise BundleError(f"existing {MANIFEST}: {exc}") from exc
    if not isinstance(old, dict):
        raise BundleError(f"existing {MANIFEST} is not an object")
    return {k: v for k, v in old.items() if k not in {"version", "parameters", "files"}}


def _load(directory: Path, expected_sha256: str | None) -> Bundle:
    if not isinstance(expected_sha256, str) or not expected_sha256:
        raise BundleError("missing bundle_sha256 pin")
    manifest = json.loads(_read(directory, MANIFEST))
    bundle_sha256 = sha256_json(manifest)
    if bundle_sha256 != expected_sha256:
        raise BundleError(f"bundle_sha256 {bundle_sha256} does not match the pin")
    files, parameters = _check_manifest(manifest)
    unexpected = {path.name for path in directory.iterdir()} - {MANIFEST, *files}
    if unexpected:
        raise BundleError(f"unexpected files in the bundle: {sorted(unexpected)}")
    raw = {name: _read(directory, name) for name in files}
    for name, data in raw.items():
        if sha256_hex(data) != files[name]:
            raise BundleError(f"{name}: hash does not match the manifest")
    text = {name: data.decode("utf-8") for name, data in raw.items()}

    schema = _parse_schema(text[SCHEMA])
    policies, annotations, reads_claims = _parse_policies(text[POLICIES], schema)
    _check_signoffs(manifest, annotations)
    catalog = parse_catalog(raw[TOOLS], raw.get(STATEMENTS))
    entity_uids = _entity_uids(json.loads(text[ENTITIES]))
    return Bundle(
        sha256=bundle_sha256,
        parameters=MappingProxyType(parameters),
        policies=policies,
        annotations=MappingProxyType(annotations),
        schema=schema,
        entities=cedarpy.Entities.from_json_str(text[ENTITIES], schema),
        entity_uids=entity_uids,
        principals=frozenset(uid for uid in entity_uids if uid.type in PRINCIPAL_TYPES),
        environment_ids=frozenset(uid.id for uid in entity_uids if uid.type == ENVIRONMENT_TYPE),
        catalog=catalog,
        claims=_claims(raw.get(CLAIMS), reads_claims, catalog, entity_uids),
        engineer_keys=_engineer_keys(manifest, entity_uids),
    )


def _engineer_keys(
    manifest: Mapping[str, object], entity_uids: frozenset[EntityUid]
) -> EngineerKeys | None:
    """The manifest's ``engineer_keys``, for engineers of the bundle only."""
    try:
        keys = keys_from_manifest(manifest)
    except SigningError as exc:
        raise BundleError(str(exc)) from exc
    engineers = {uid.id for uid in entity_uids if uid.type == ENGINEER_TYPE}
    if keys is not None and not set(keys.keys) <= engineers:
        raise BundleError(f"{MANIFEST_KEY}: keys for principals that are not engineers")
    return keys


def _claims(
    data: bytes | None, needed: bool, catalog: Catalog, entity_uids: frozenset[EntityUid]
) -> ClaimTable | None:
    """The claims table, present exactly when a policy reads ``context.unbacked_claims``, with
    the bundle's engineers as the names its authority claims are checked against."""
    if needed and data is None:
        raise BundleError(f"a policy reads context.{CLAIMS_FACT} but the bundle has no {CLAIMS}")
    if data is None:
        return None
    if not needed:
        raise BundleError(f"{CLAIMS} is in the bundle but no policy reads context.{CLAIMS_FACT}")
    engineers = frozenset(uid.id for uid in entity_uids if uid.type == ENGINEER_TYPE)
    try:
        return replace(load_claim_table(data, catalog), engineer_ids=engineers)
    except ClaimTableError as exc:
        raise BundleError(str(exc)) from exc


def _read(directory: Path, name: str) -> bytes:
    try:
        return (directory / name).read_bytes()
    except OSError as exc:
        raise BundleError(f"{name}: cannot read ({exc.strerror})") from exc


def _check_manifest(manifest: object) -> tuple[dict[str, str], dict[str, object]]:
    if not isinstance(manifest, dict) or manifest.get("version") != MANIFEST_VERSION:
        raise BundleError(f"manifest must be an object with version {MANIFEST_VERSION}")
    files = manifest.get("files")
    if not isinstance(files, dict) or not (
        set(BUNDLE_FILES) <= set(files) <= {*BUNDLE_FILES, *OPTIONAL_FILES}
    ):
        raise BundleError(
            f"manifest files must be {sorted(BUNDLE_FILES)}, plus optionally {list(OPTIONAL_FILES)}"
        )
    return files, _check_parameters(manifest.get("parameters"))


def _check_parameters(parameters: object) -> dict[str, object]:
    if not isinstance(parameters, dict):
        raise BundleError("manifest parameters must be an object")
    max_age = parameters.get("approval_max_age_seconds")
    if type(max_age) is not int or max_age <= 0:
        raise BundleError("parameters.approval_max_age_seconds must be a positive integer")
    try:
        canonical_json(parameters)  # no floats or exotic types in hashed material
    except CanonicalJsonError as exc:
        raise BundleError(f"parameters: {exc}") from exc
    return dict(parameters)


def _parse_schema(text: str) -> cedarpy.Schema:
    schema = cedarpy.Schema.from_str(text)
    if _OPTIONAL_ATTRIBUTE.search(str(schema)):
        raise BundleError(
            "schema declares an optional attribute; forbid conditions would fail open"
        )
    return schema


def _parse_policies(
    text: str, schema: cedarpy.Schema
) -> tuple[cedarpy.PolicySet, dict[str, PolicyAnnotations], bool]:
    """The policy set keyed by @id, each policy's annotations, and whether any reads claims."""
    est = json.loads(cedarpy.policies_to_json_str(text))
    if est.get("templates") or est.get("templateLinks"):
        raise BundleError("policy templates are not allowed")
    if not est.get("staticPolicies"):
        raise BundleError("bundle has no policies")
    by_id: dict[str, dict[str, object]] = {}
    annotations: dict[str, PolicyAnnotations] = {}
    for position, policy in est["staticPolicies"].items():
        notes = policy.get("annotations") or {}
        policy_id = _annotation(notes, "id", position)
        if policy_id in by_id:
            raise BundleError(f"duplicate @id {policy_id!r}")
        by_id[policy_id] = policy
        clause = _annotation(notes, "clause", policy_id)
        forbid = policy["effect"] == "forbid"
        if not forbid and clause != BASELINE_CLAUSE:
            raise BundleError(f"permit {policy_id!r}: only @clause({BASELINE_CLAUSE!r}) may permit")
        if forbid and _uses_has(policy.get("conditions")):
            raise BundleError(f"forbid {policy_id!r}: `has` in a forbid condition fails open")
        annotations[policy_id] = PolicyAnnotations(
            clause=clause, on_deny=_on_deny(notes, policy_id) if forbid else None
        )
    validation = cedarpy.validate_policies(text, schema)
    if not validation.validation_passed:
        raise BundleError(f"schema validation failed: {[str(e) for e in validation.errors]}")
    rekeyed = cedarpy.PolicySet.from_json_str(json.dumps({**est, "staticPolicies": by_id}))
    return rekeyed, annotations, reads_claims_fact(est["staticPolicies"])


def _uses_has(node: object) -> bool:
    """Whether the policy JSON contains a ``has`` test (a record key named "has" also counts)."""
    if isinstance(node, dict):
        return "has" in node or any(_uses_has(value) for value in node.values())
    return isinstance(node, list) and any(_uses_has(value) for value in node)


def _check_signoffs(
    manifest: dict[str, object], annotations: Mapping[str, PolicyAnnotations]
) -> None:
    """Runbook policies and the manifest's signed-off ``rules`` must match one to one."""
    if "rules" not in manifest:
        raise BundleError("manifest has no rules (sign-off) section")
    listed: dict[str, str] = {}  # policy id -> clause id
    for clause_id, rule in _RULES.validate_python(manifest["rules"]).items():
        if rule.signoff.status != "approved":
            raise BundleError(
                f"rule {clause_id}: sign-off is {rule.signoff.status!r}, not approved"
            )
        listed |= dict.fromkeys(rule.policies, clause_id)
    for policy_id, notes in annotations.items():
        if notes.clause != BASELINE_CLAUSE and listed.get(policy_id) != notes.clause:
            raise BundleError(
                f"policy {policy_id!r}: not listed under rule {notes.clause} in the manifest"
            )
    missing = sorted(set(listed) - set(annotations))
    if missing:
        raise BundleError(f"manifest rules list policies that are not in the bundle: {missing}")


def _annotation(notes: Mapping[str, object], key: str, policy_id: str) -> str:
    value = notes.get(key)
    if not isinstance(value, str) or not value.strip():
        raise BundleError(f"policy {policy_id!r}: missing or empty @{key}")
    return value


def _on_deny(notes: Mapping[str, object], policy_id: str) -> OnDeny:
    match notes.get("on_deny"):
        case "deny" | "require_approval" as value:
            return value
    raise BundleError(f"forbid {policy_id!r}: @on_deny must be one of {get_args(OnDeny)}")


def _entity_uids(entities: object) -> frozenset[EntityUid]:
    if not isinstance(entities, list):
        raise BundleError("entities.json must be a list")
    uids = [EntityUid.model_validate(entity["uid"]) for entity in entities]
    if len(set(uids)) != len(uids):
        raise BundleError("entities.json has duplicate uids")
    if any(uid.type == ACTION_TYPE for uid in uids):
        raise BundleError("entities.json must not list action entities")
    return frozenset(uids)
