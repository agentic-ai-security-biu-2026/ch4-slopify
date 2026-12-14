"""The policy the checker judges against: the compiled IR plus the bundle's data files.

Everything is tied to the bundle hash the log records: the manifest gives ``bundle_sha256`` and
the hashes of ``entities.json``, ``tools.yaml`` and ``claims.yaml``; each IR rule's signed
back-translation must hash to its manifest ``text_sha256``; a window calendar is read only from a
file whose sha256 is the one the manifest pins under ``sources``. The signature covers the text,
not the IR's structured fields (an elevation's ``max_age``, a rule's tiers or actions), so each
rule's back-translation is regenerated from its fields against those pinned files and must be
the signed text exactly: an IR file edited after sign-off is refused, never judged by (red-team
finding: editing P3a's ``max_age`` in a copy of the evidence folder changed its verdicts). Cedar
text is never read.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from clausewall.canonical import sha256_hex, sha256_json
from clausewall.catalog import Catalog, Environment, Inventory, load_catalog
from clausewall.claim_table import CLAIMS_FILE, ClaimTable, ClaimTableError, load_claim_table
from clausewall.compiler.backtranslate import signoff_problem
from clausewall.compiler.ir import AnyRule, Calendar, Signoff, load_calendar, load_rule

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


def _bind_fields(
    rules: tuple[AnyRule, ...],
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    claims: ClaimTable | None,
) -> None:
    """Each rule's fields must give back exactly its signed text (module docstring). A window
    rule whose calendar was not found is not judged at all, so it is skipped here."""
    for rule in rules:
        if rule.kind == "window" and rule.calendar not in calendars:
            continue
        try:
            problem = signoff_problem(rule, catalog, inventory, calendars, claims)
        except (ValueError, KeyError) as exc:
            problem = str(exc)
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
        text_sha = entry.get("signoff", {}).get("text_sha256") if isinstance(entry, dict) else None
        if not isinstance(rule.signoff, Signoff) or text_sha != sha256_hex(
            rule.signoff.back_translation.encode("utf-8")
        ):
            raise AuditCheckInputError(
                f"IR rule {rule.clause_id} is not the one signed into this bundle"
            )
        rules.append(rule)
    if {r.clause_id for r in rules} != set(signed):
        raise AuditCheckInputError("the IR rules and the bundle's signed rules differ")
    return tuple(rules)


def _calendar_file(
    name: str, manifest: Mapping[str, object], roots: tuple[Path, ...]
) -> Path | None:
    """The file ``<name>.yaml`` pinned under ``sources``, found below one of ``roots``."""
    sources = manifest.get("sources")
    if not isinstance(sources, dict):
        return None
    for source, digest in sorted(sources.items()):
        if Path(source).name != f"{name}.yaml":
            continue
        for root in roots:
            candidate: Path = root / str(source)
            if candidate.is_file() and sha256_hex(candidate.read_bytes()) == digest:
                return candidate
    return None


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


def load_policy(bundle_dir: Path, evidence_dir: Path) -> Policy:
    manifest = _manifest(bundle_dir)
    try:
        tiers, principals, inventory = _entities(
            _pinned_file(bundle_dir, manifest, "entities.json")
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise AuditCheckInputError(f"entities.json is malformed: {exc}") from exc
    _pinned_file(bundle_dir, manifest, "tools.yaml")
    try:
        catalog = load_catalog(bundle_dir / "tools.yaml")
    except (ValidationError, ValueError) as exc:
        raise AuditCheckInputError(f"tools.yaml is malformed: {exc}") from exc
    rules = _rules(evidence_dir, manifest)
    roots = _roots(bundle_dir, evidence_dir, Path.cwd())
    calendars: dict[str, Calendar] = {}
    windows: dict[str, tuple[Window, ...]] = {}
    missing: list[str] = []
    for rule in rules:
        if rule.kind != "window":
            continue
        found = _calendar_file(rule.calendar, manifest, roots)
        if found is None:
            missing.append(rule.clause_id)
        else:
            calendars[rule.calendar] = load_calendar(found)
            windows[rule.clause_id] = calendars[rule.calendar].utc_windows()
    _bind_fields(rules, catalog, inventory, calendars, _claims(bundle_dir, manifest, catalog))
    return Policy(
        bundle_sha256=sha256_json(manifest),
        rules=rules,
        catalog=catalog,
        tiers=tiers,
        principals=principals,
        windows=windows,
        missing_calendars=tuple(missing),
        approval_max_age_seconds=_max_age(manifest),
    )
