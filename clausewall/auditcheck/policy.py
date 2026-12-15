"""The policy the checker judges against: the compiled IR plus the bundle's data files.

Everything is tied to the bundle hash the log records: the manifest gives ``bundle_sha256`` and
the hashes of ``entities.json``, ``tools.yaml`` and ``claims.yaml``; each IR rule's signed
back-translation must hash to its manifest ``text_sha256``; a window calendar is read only from a
file whose sha256 is the one the manifest pins under ``sources``. The signature covers the text,
not the IR's structured fields (an elevation's ``max_age``, a rule's tiers or actions), so each
rule's back-translation is regenerated from its fields against those pinned files and must be
the signed text exactly: an IR file edited after sign-off is refused, never judged by (red-team
finding: editing P3a's ``max_age`` in a copy of the evidence folder changed its verdicts). Each
sign-off's Ed25519 signature must verify, by the signer's key pinned in the manifest's
``engineer_keys``, over today's statement (residual R1): a hand-written sign-off is refused. The
keys are parsed and the signature verified by the checker's own code (``ed25519``), not by
``clausewall.signing``. Cedar text is never read.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from clausewall.canonical import sha256_hex, sha256_json
from clausewall.catalog import Catalog, Environment, Inventory, parse_catalog
from clausewall.claim_table import CLAIMS_FILE, ClaimTable, ClaimTableError, load_claim_table
from clausewall.ir import AnyRule, Calendar, Signoff, load_rule
from clausewall.signoff_text.backtranslate import (
    back_translation_parts,
    runbook_name,
    signoff_problem,
)
from clausewall.signoff_text.statement import signed_statement
from clausewall.sql_statements import STATEMENTS_FILE

from .ed25519 import (
    PinnedKeyError,
    PinnedKeys,
    definitions_payload,
    pinned_keys,
    signoff_payload,
    verify,
)
from .model import AuditCheckInputError

Window = tuple[str, datetime, datetime]


@dataclass(frozen=True)
class Policy:
    bundle_sha256: str
    rules: tuple[AnyRule, ...]
    catalog: Catalog
    tiers: Mapping[str, str]  # environment id -> tier
    principals: Mapping[str, str]  # "Engineer::alice" -> "Engineer" (agents and engineers)
    windows: Mapping[str, tuple[Window, ...]]  # clause id -> its calendar's UTC windows
    missing_calendars: tuple[str, ...]  # clause ids whose calendar file could not be found
    approval_max_age_seconds: int | None
    engineer_keys: PinnedKeys | None = None  # the manifest's pinned keys; None: none pinned
    claims: ClaimTable | None = None  # P4's signed table: its channels (section 5.2)


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise AuditCheckInputError(f"cannot read {path}: {exc}") from exc


def _manifest(bundle_dir: Path) -> dict[str, object]:
    try:
        manifest = json.loads(_read(bundle_dir / "manifest.json"))
    except ValueError as exc:
        raise AuditCheckInputError(f"{bundle_dir}/manifest.json is not JSON") from exc
    if not isinstance(manifest, dict):
        raise AuditCheckInputError(f"{bundle_dir}/manifest.json is not an object")
    return manifest


def _pinned_file(bundle_dir: Path, manifest: Mapping[str, object], name: str) -> bytes:
    data = _read(bundle_dir / name)
    files = manifest.get("files")
    if not isinstance(files, dict) or files.get(name) != sha256_hex(data):
        raise AuditCheckInputError(f"{name} does not match its hash in the bundle manifest")
    return data


def _entities(data: bytes) -> tuple[dict[str, str], dict[str, str], Inventory]:
    """Tiers, principals, and the inventory ``entities.json`` was compiled from (same order)."""
    tiers: dict[str, str] = {}
    principals: dict[str, str] = {}
    agents: list[str] = []
    engineers: list[str] = []
    for entity in json.loads(data):
        kind = str(entity["uid"]["type"]).removeprefix("Slopify::")
        uid = str(entity["uid"]["id"])
        if kind == "Environment":
            tiers[uid] = str(entity["attrs"]["tier"])
        elif kind in ("Agent", "Engineer"):
            principals[f"{kind}::{uid}"] = kind
            (agents if kind == "Agent" else engineers).append(uid)
    inventory = Inventory(
        environments=tuple(
            Environment.model_validate({"id": env, "tier": tier}) for env, tier in tiers.items()
        ),
        agents=tuple(agents),
        engineers=tuple(engineers),
    )
    return tiers, principals, inventory


def _claims(
    bundle_dir: Path, manifest: Mapping[str, object], catalog: Catalog
) -> ClaimTable | None:
    files = manifest.get("files")
    if not isinstance(files, dict) or CLAIMS_FILE not in files:
        return None
    try:
        return load_claim_table(_pinned_file(bundle_dir, manifest, CLAIMS_FILE), catalog)
    except ClaimTableError as exc:
        raise AuditCheckInputError(f"{CLAIMS_FILE} is malformed: {exc}") from exc


def _signed_problem(
    rule: AnyRule,
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    claims: ClaimTable | None,
    keys: PinnedKeys | None,
    definitions: Mapping[str, object] | None = None,
) -> str | None:
    """Today's text must be the signed one, and the signer's pinned key must have signed
    today's statement (``clausewall.signoff_text.statement``); a rule that binds the shared
    definitions needs their sign-off in the manifest (``definitions``) to verify too."""
    problem = signoff_problem(rule, catalog, inventory, calendars, claims)
    if problem is not None:
        return problem
    parts = back_translation_parts(rule, catalog, inventory, calendars, claims)
    problem = _signature_problem(rule, signed_statement(rule.clause_id, parts), keys)
    if problem is None and parts.definitions is not None:
        return _definitions_problem(definitions, parts.definitions, keys, inventory.engineers)
    return problem


def _definitions_problem(
    entry: Mapping[str, object] | None,
    digest: str,
    keys: PinnedKeys | None,
    engineers: tuple[str, ...],
) -> str | None:
    """The checker's own check of the shared definitions' sign-off (CONTRACTS.md section 8):
    over exactly the sha256 of the definitions regenerated from the pinned catalog."""
    signoff = None if entry is None else entry.get("signoff")
    if not isinstance(signoff, dict):
        return "the shared definitions it binds are not signed into this bundle"
    signed_by, signed_at = signoff.get("signed_by"), signoff.get("signed_at")
    if signoff.get("status") != "approved" or not isinstance(signed_at, str):
        return "the shared definitions it binds are not approved"
    if signoff.get("statement_sha256") != digest or signoff.get("text_sha256") != digest:
        return "the shared definitions signed are not today's"
    if not isinstance(signed_by, str) or signed_by not in engineers:
        return f"the definitions were signed by {signed_by!r}, not an inventory engineer"
    if keys is None:
        return "no engineer public keys pinned in the manifest to verify the definitions against"
    payload = definitions_payload(
        definitions_sha256=digest, status="approved", signed_by=signed_by, signed_at=signed_at
    )
    problem = verify(keys, signed_by, payload, signoff.get("signature"))
    return None if problem is None else f"definitions signature invalid: {problem}"


def _signature_problem(rule: AnyRule, statement: str, keys: PinnedKeys | None) -> str | None:
    """The checker's own check of a sign-off's Ed25519 signature (CONTRACTS.md section 8): by
    the signer's pinned key over the payload naming today's statement, position and status."""
    signoff = rule.signoff
    if not isinstance(signoff, Signoff):
        return None  # a pending sign-off is signoff_problem's to report
    if signoff.signature is None or signoff.statement_sha256 is None:
        return "unsigned: the sign-off carries no Ed25519 signature"
    if keys is None:
        return "no engineer public keys pinned in the manifest to verify the signature against"
    digest = sha256_hex(statement.encode("utf-8"))
    if signoff.statement_sha256 != digest:
        return "stale: the signed statement is not today's"
    payload = signoff_payload(
        clause_id=rule.clause_id,
        file=runbook_name(rule.source.file),
        line=rule.source.line,
        source_sha256=rule.source.sha256,
        statement_sha256=digest,
        status=signoff.status,
        signed_by=signoff.signed_by,
        signed_at=signoff.signed_at,
    )
    problem = verify(keys, signoff.signed_by, payload, signoff.signature.model_dump())
    return None if problem is None else f"signature invalid: {problem}"


def _bind_fields(
    rules: tuple[AnyRule, ...],
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    claims: ClaimTable | None,
    keys: PinnedKeys | None,
    definitions: Mapping[str, object] | None = None,
) -> None:
    """Each rule's fields must give back exactly its signed text (module docstring), and its
    Ed25519 sign-off must verify against the pinned key of its signer. A window rule whose
    calendar was not found is not judged at all, so it is skipped here."""
    for rule in rules:
        if rule.kind == "window" and rule.calendar not in calendars:
            continue
        try:
            problem = _signed_problem(
                rule, catalog, inventory, calendars, claims, keys, definitions
            )
        except Exception as exc:  # any failure to regenerate is a refusal, never a crash
            problem = f"{type(exc).__name__}: {exc}"
        if problem is not None:
            raise AuditCheckInputError(
                f"IR rule {rule.clause_id}: its fields do not give back its signed text, so "
                f"they were changed after sign-off or belong to another bundle ({problem}); "
                "nothing was judged"
            )


def _rules(evidence_dir: Path, manifest: Mapping[str, object]) -> tuple[AnyRule, ...]:
    paths = sorted((evidence_dir / "ir").glob("*.json"))
    if not paths:
        raise AuditCheckInputError(f"no IR rules in {evidence_dir}/ir")
    signed = manifest.get("rules")
    if not isinstance(signed, dict):
        raise AuditCheckInputError("the bundle manifest has no rules")
    rules = []
    for path in paths:
        try:
            rule = load_rule(path)
        except (ValidationError, ValueError) as exc:
            raise AuditCheckInputError(f"{path} is not a valid IR rule: {exc}") from exc
        entry = signed.get(rule.clause_id)
        recorded = entry.get("signoff", {}) if isinstance(entry, dict) else {}
        recorded = recorded if isinstance(recorded, dict) else {}
        if (
            not isinstance(rule.signoff, Signoff)
            or recorded.get("text_sha256")
            != sha256_hex(rule.signoff.back_translation.encode("utf-8"))
            or recorded.get("signature") != _dumped(rule.signoff.signature)
        ):
            raise AuditCheckInputError(
                f"IR rule {rule.clause_id} is not the one signed into this bundle"
            )
        rules.append(rule)
    if {r.clause_id for r in rules} != set(signed):
        raise AuditCheckInputError("the IR rules and the bundle's signed rules differ")
    return tuple(rules)


def _dumped(signature: object) -> object:
    return signature.model_dump(mode="json") if isinstance(signature, BaseModel) else None


def _keys(manifest: Mapping[str, object]) -> PinnedKeys | None:
    try:
        return pinned_keys(manifest)
    except PinnedKeyError as exc:
        raise AuditCheckInputError(f"the bundle manifest's engineer keys: {exc}") from exc


def _calendar_bytes(
    name: str, manifest: Mapping[str, object], roots: tuple[Path, ...]
) -> bytes | None:
    """The bytes of the file ``<name>.yaml`` pinned under ``sources``, found below one of
    ``roots``: the bytes that were hashed, so the file cannot change between hash and parse."""
    sources = manifest.get("sources")
    if not isinstance(sources, dict):
        return None
    for source, digest in sorted(sources.items()):
        if Path(source).name != f"{name}.yaml":
            continue
        for root in roots:
            candidate: Path = root / str(source)
            if not candidate.is_file():
                continue
            data = _read(candidate)
            if sha256_hex(data) == digest:
                return data
    return None


def _parsed_yaml(data: bytes, name: str) -> object:
    try:
        return yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise AuditCheckInputError(f"{name} is malformed: {exc}") from exc


def _roots(*anchors: Path) -> tuple[Path, ...]:
    seen: list[Path] = []
    for anchor in anchors:
        for path in (anchor.resolve(), *anchor.resolve().parents):
            if path not in seen:
                seen.append(path)
    return tuple(seen)


def _max_age(manifest: Mapping[str, object]) -> int | None:
    parameters = manifest.get("parameters")
    value = parameters.get("approval_max_age_seconds") if isinstance(parameters, dict) else None
    return value if isinstance(value, int) else None


def _catalog(bundle_dir: Path, manifest: Mapping[str, object]) -> Catalog:
    """The pinned ``tools.yaml``, with the approved writes of ``statements.yaml`` if pinned too."""
    tools = _pinned_file(bundle_dir, manifest, "tools.yaml")
    files = manifest.get("files")
    pinned = isinstance(files, dict) and STATEMENTS_FILE in files
    statements = _pinned_file(bundle_dir, manifest, STATEMENTS_FILE) if pinned else None
    try:
        return parse_catalog(tools, statements)
    except (ValueError, yaml.YAMLError) as exc:
        raise AuditCheckInputError(f"tools.yaml is malformed: {exc}") from exc


def load_policy(bundle_dir: Path, evidence_dir: Path) -> Policy:
    manifest = _manifest(bundle_dir)
    try:
        tiers, principals, inventory = _entities(
            _pinned_file(bundle_dir, manifest, "entities.json")
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise AuditCheckInputError(f"entities.json is malformed: {exc}") from exc
    catalog = _catalog(bundle_dir, manifest)
    rules = _rules(evidence_dir, manifest)
    roots = _roots(bundle_dir, evidence_dir, Path.cwd())
    calendars: dict[str, Calendar] = {}
    windows: dict[str, tuple[Window, ...]] = {}
    missing: list[str] = []
    for rule in rules:
        if rule.kind != "window":
            continue
        found = _calendar_bytes(rule.calendar, manifest, roots)
        if found is None:
            missing.append(rule.clause_id)
            continue
        try:
            calendar = Calendar.model_validate(_parsed_yaml(found, f"{rule.calendar}.yaml"))
        except (ValidationError, ValueError) as exc:
            raise AuditCheckInputError(f"{rule.calendar}.yaml is malformed: {exc}") from exc
        calendars[rule.calendar] = calendar
        windows[rule.clause_id] = calendar.utc_windows()
    keys = _keys(manifest)
    claims = _claims(bundle_dir, manifest, catalog)
    # the manifest's raw entry, read by this checker's own code (not the compiler's models)
    entry = manifest.get("definitions")
    definitions = entry if isinstance(entry, dict) else None
    _bind_fields(rules, catalog, inventory, calendars, claims, keys, definitions)
    return Policy(
        bundle_sha256=sha256_json(manifest),
        rules=rules,
        catalog=catalog,
        tiers=tiers,
        principals=principals,
        windows=windows,
        missing_calendars=tuple(missing),
        approval_max_age_seconds=_max_age(manifest),
        engineer_keys=keys,
        claims=claims,
    )
