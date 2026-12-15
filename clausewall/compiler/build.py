"""The build pipeline: runbook -> clauses -> rules -> signed-off check -> sealed, tested bundle.

No bundle is written if any clause is refused, the rules conflict, a rule is not approved over
exactly its current back-translation, or a signed clause is no longer in the runbook (a rule
cannot disappear silently: it must be retired on purpose by a signed removal, ``remove_signoff``,
``removals.py``). The
bundle is staged, sealed and loaded with ``load_bundle``; then the cases generated from the same
rules run against it. Only if every case passes does it replace ``out``, with the IR and the
cases beside it in ``<out>.evidence`` (outside the hash).

Output is reproducible: same inputs, same bytes and the same bundle hash. Paths in the manifest
are POSIX paths relative to ``root``; there is no build time in it.
"""

import json
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import cedarpy
import yaml

import clausewall
from clausewall.bundle import (
    BASELINE_CLAUSE,
    CLAIMS,
    ENTITIES,
    MANIFEST,
    POLICIES,
    SCHEMA,
    TOOLS,
    load_bundle,
    seal_bundle,
)
from clausewall.canonical import sha256_hex, sha256_json, utc_text
from clausewall.catalog import Catalog, Inventory
from clausewall.claim_table import ClaimTable, ClaimTableError, load_claim_table
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.backtranslate import (
    CLAIMS_EVIDENCE,
    STALE,
    STALE_STORED,
    BackTranslation,
    back_translation_parts,
    signoff_problem,
)
from clausewall.compiler.cases import CaseResult, cases_to_json, generate_cases, run_cases
from clausewall.compiler.clauses import Clause, split_clauses
from clausewall.compiler.definitions import (
    DEFINITIONS_FILE,
    definitions_text,
    load_definitions_signoff,
    record_definitions_signoff,
)
from clausewall.compiler.emit_cedar import (
    emit_entities,
    emit_policies,
    emit_schema,
    policy_ids,
    rule_policies,
)
from clausewall.compiler.ir import (
    AnyRule,
    ApprovalRule,
    Calendar,
    ElevationRule,
    EvidenceRule,
    PendingSignoff,
    Signoff,
)
from clausewall.compiler.lexicon import (
    LEXICON_PATH,
    VOCABULARY_NAME,
    Lexicon,
    LexiconError,
    check_lexicon,
    parse_lexicon,
    verb_words,
)
from clausewall.compiler.patterns import parse_clause
from clausewall.compiler.removals import (
    REMOVALS_NAME,
    Removal,
    load_removals,
    record_removal,
    removal_payload,
    removal_problem,
    signoff_sha256,
)
from clausewall.compiler.signoffs import (
    STORE_NAME,
    load_signoffs,
    record_signoff,
)
from clausewall.compiler.statement import (
    definitions_payload_for,
    definitions_problem,
    payload_for,
    signature_problem,
    signature_record,
    signed_statement,
    statement_sha256,
)
from clausewall.compiler.validate import Problem, durations, overlap_problems, validate_rules
from clausewall.signing import (
    KEYS_FILE,
    MANIFEST_KEY,
    EngineerKeys,
    SigningError,
    check_not_lab,
    load_keys_file,
    sign,
    signing_key,
)

BASELINE_NAME = "baseline.cedar"
INVENTORY_NAME = "inventory.yaml"
CASES_NAME = "cases.json"
# With no approval rule no policy reads fresh_approver_count, so this value decides nothing; the
# smallest positive value keeps it fail-closed (an approval is fresh for under a second).
NO_APPROVAL_MAX_AGE_SECONDS = 1
_PACKAGE_ROOT = Path(clausewall.__file__).resolve().parent.parent


class BuildError(ValueError):
    """An input file is unusable, or the build produced a bundle that does not verify."""


@dataclass(frozen=True)
class Inputs:
    clauses: tuple[Clause, ...]
    catalog: Catalog
    inventory: Inventory
    calendars: Mapping[str, Calendar]
    baseline: str
    lexicon: Lexicon  # the core grammar plus this policy set's vocabulary.yaml
    tools_yaml: bytes  # copied byte for byte into the bundle
    claims: ClaimTable | None  # claims.yaml of the set, if it has one (checked against tools)
    claims_yaml: bytes | None  # copied byte for byte into the bundle when a rule uses it
    sources: Mapping[str, str]  # relative path -> sha256 of the raw bytes
    keys: EngineerKeys | None  # engineers.pub.yaml of the set; None: no sign-off verifies
    # the sign-off of the shared definitions (definitions.signoff.json), if any
    definitions: Signoff | None = None


@dataclass(frozen=True)
class RuleResult:
    rule: AnyRule  # carries the stored sign-off, or a pending one
    text: str  # today's back-translation
    problem: str | None  # None: approved over exactly ``text`` by an inventory engineer, signed
    policy_ids: tuple[str, ...]
    statement: str = ""  # today's signed statement: the head of ``text``, the detail by hash
    definitions: str | None = None  # sha256 of the shared definitions it binds, if any


@dataclass(frozen=True)
class BuildResult:
    clauses: tuple[Clause, ...]
    rules: tuple[RuleResult, ...]
    refusals: tuple[Refusal, ...]
    problems: tuple[Problem, ...]  # across rules
    cases: tuple[CaseResult, ...]  # empty: the build stopped before the cases gate
    bundle_sha256: str | None  # None: no bundle was written
    orphaned: tuple[str, ...] = ()  # signed clause ids that are no longer in the runbook
    warnings: tuple[Problem, ...] = ()  # across rules, reported but not blocking

    @property
    def unsigned(self) -> tuple[RuleResult, ...]:
        return tuple(result for result in self.rules if result.problem is not None)


def evidence_dir(out: Path) -> Path:
    """Where the IR and the cases of the bundle ``out`` are written: a sibling directory."""
    return out.with_name(f"{out.name}.evidence")


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise BuildError(
            f"{path} is not inside {root}, the directory clausewall was run from. Every input is "
            "recorded by its path relative to that directory (the repository root), so the "
            "runbook and the policy set must be under it: run clausewall from a directory that "
            "contains them (cd to the repository root), or copy them under it."
        ) from exc


def check_baseline(text: str) -> frozenset[str]:
    """The ids of the baseline permits; anything but annotated ``B-*`` permits is an error."""
    try:
        est = json.loads(cedarpy.policies_to_json_str(text))
    except Exception as exc:  # cedarpy raises plain exceptions on parse errors
        raise BuildError(f"{BASELINE_NAME}: {exc}") from exc
    if est.get("templates") or est.get("templateLinks") or not est.get("staticPolicies"):
        raise BuildError(f"{BASELINE_NAME}: must hold permits only, and at least one")
    ids = []
    for policy in est["staticPolicies"].values():
        notes = policy.get("annotations") or {}
        policy_id = notes.get("id") or ""
        if (
            policy["effect"] != "permit"
            or notes.get("clause") != BASELINE_CLAUSE
            or not policy_id.startswith("B-")
        ):
            raise BuildError(
                f"{BASELINE_NAME}: every policy must be a permit with @clause"
                f'("{BASELINE_CLAUSE}") and an @id starting "B-" (got {policy_id!r})'
            )
        ids.append(policy_id)
    if len(set(ids)) != len(ids):
        raise BuildError(f"{BASELINE_NAME}: duplicate @id")
    return frozenset(ids)


def load_inputs(root: Path, runbook: Path, policies_dir: Path) -> Inputs:
    """Read every data file exactly once; ``sources`` pins each one by the hash of its bytes.

    The calendars read are those the set's vocabulary names and that exist beside it; a rule
    naming a calendar that has no file is refused (``unknown_calendar``), never guessed. The
    claims table is read if the set has one; a claims rule without it cannot be built.
    """
    core_bytes = LEXICON_PATH.read_bytes()
    vocabulary_path = policies_dir / VOCABULARY_NAME
    vocabulary_bytes = vocabulary_path.read_bytes()
    try:
        lexicon = parse_lexicon(yaml.safe_load(core_bytes), yaml.safe_load(vocabulary_bytes) or {})
    except LexiconError as exc:
        raise BuildError(f"{vocabulary_path}: {exc}") from exc
    calendars = sorted(set(lexicon.tables["calendars"].values()))
    files = _data_files(policies_dir, calendars)
    raw = {name: (policies_dir / name).read_bytes() for name in files}
    raw[VOCABULARY_NAME] = vocabulary_bytes
    runbook_bytes = runbook.read_bytes()
    catalog = Catalog.model_validate(yaml.safe_load(raw[TOOLS]))
    inventory = Inventory.model_validate(yaml.safe_load(raw[INVENTORY_NAME]))
    try:
        check_lexicon(lexicon, catalog, inventory)
    except LexiconError as exc:
        raise BuildError(f"{vocabulary_path}: {exc}") from exc
    claims_yaml = raw.get(CLAIMS)
    claims = _claim_table(claims_yaml, catalog)  # refused before the runbook is split
    keys = _keys(raw.get(KEYS_FILE), inventory)
    return Inputs(
        clauses=split_clauses(
            runbook_bytes.decode("utf-8"), _relative(runbook, root), verb_words(lexicon)
        ),
        catalog=catalog,
        inventory=inventory,
        calendars=_read_calendars(raw, calendars),
        baseline=raw[BASELINE_NAME].decode("utf-8"),
        lexicon=lexicon,
        tools_yaml=raw[TOOLS],
        claims=claims,
        claims_yaml=claims_yaml,
        sources=_source_hashes(root, runbook, runbook_bytes, policies_dir, raw, core_bytes),
        keys=keys,
        definitions=_definitions_signoff(policies_dir),
    )


def _data_files(policies_dir: Path, calendars: Sequence[str]) -> tuple[str, ...]:
    """The set's files to read (besides the vocabulary): the required ones, then each
    calendar, claims table and keys file that exists."""
    optional = (*(f"{name}.yaml" for name in calendars), CLAIMS, KEYS_FILE)
    present = (name for name in optional if (policies_dir / name).exists())
    return (TOOLS, INVENTORY_NAME, BASELINE_NAME, *present)


def _read_calendars(raw: Mapping[str, bytes], calendars: Sequence[str]) -> dict[str, Calendar]:
    """Each named calendar that has a file; one without a file is refused later, by the rule."""
    return {
        c: Calendar.model_validate(yaml.safe_load(raw[f"{c}.yaml"]))
        for c in calendars
        if f"{c}.yaml" in raw
    }


def _claim_table(claims_yaml: bytes | None, catalog: Catalog) -> ClaimTable | None:
    if claims_yaml is None:
        return None
    try:
        return load_claim_table(claims_yaml, catalog)
    except ClaimTableError as exc:
        raise BuildError(str(exc)) from exc


def _source_hashes(
    root: Path,
    runbook: Path,
    runbook_bytes: bytes,
    policies_dir: Path,
    raw: Mapping[str, bytes],
    core_bytes: bytes,
) -> dict[str, str]:
    """The sha256 of every input read, keyed by its POSIX path (relative to ``root``; the
    packaged core lexicon's relative to the package root), sorted by path."""
    sources = {_relative(runbook, root): sha256_hex(runbook_bytes)}
    sources |= {_relative(policies_dir / n, root): sha256_hex(data) for n, data in raw.items()}
    sources[LEXICON_PATH.relative_to(_PACKAGE_ROOT).as_posix()] = sha256_hex(core_bytes)
    return dict(sorted(sources.items()))


def _definitions_signoff(policies_dir: Path) -> Signoff | None:
    try:
        return load_definitions_signoff(policies_dir / DEFINITIONS_FILE)
    except ValueError as exc:
        raise BuildError(f"{DEFINITIONS_FILE}: {exc}") from exc


def _keys(data: bytes | None, inventory: Inventory) -> EngineerKeys | None:
    """The set's pinned public keys: only for engineers of the inventory, and never a
    published lab key in a file that does not say ``lab: true``."""
    if data is None:
        return None
    try:
        keys = load_keys_file(data)
        check_not_lab(keys)
    except SigningError as exc:
        raise BuildError(str(exc)) from exc
    strangers = sorted(set(keys.keys) - set(inventory.engineers))
    if strangers:
        raise BuildError(f"{KEYS_FILE}: not engineers in the inventory: {', '.join(strangers)}")
    return keys


def _problem(
    rule: AnyRule, inputs: Inputs, statement: str, definitions: str | None = None
) -> str | None:
    """None only if the rule is approved over exactly today's back-translation by an
    inventory engineer whose pinned key signed exactly today's statement, and, for a rule that
    binds the shared definitions (``definitions``: their sha256), they are signed too."""
    problem = _rule_problem(rule, inputs, statement)
    if problem is None and definitions is not None:
        return definitions_problem(
            inputs.definitions, inputs.catalog, inputs.keys, inputs.inventory.engineers
        )
    return problem


def _rule_problem(rule: AnyRule, inputs: Inputs, statement: str) -> str | None:
    problem = signoff_problem(
        rule, inputs.catalog, inputs.inventory, inputs.calendars, inputs.claims
    )
    signoff = rule.signoff  # approved whenever ``problem`` is None; isinstance narrows it
    if (
        problem == STALE
        and isinstance(signoff, Signoff)
        and signoff.statement_sha256 == statement_sha256(statement)
    ):
        # the signed statement is today's, so the rule compiles to what was signed: only the
        # stored back-translation can have changed
        problem = STALE_STORED
    if (
        problem is None
        and isinstance(signoff, Signoff)
        and signoff.signed_by not in inputs.inventory.engineers
    ):
        return f"signed by {signoff.signed_by!r}, who is not an engineer in the inventory"
    return problem or signature_problem(rule, statement, inputs.keys)


def _parts(rule: AnyRule, inputs: Inputs) -> BackTranslation:
    """Today's back-translation; a claims rule in a set without ``claims.yaml`` is an error."""
    if uses_claims(rule) and inputs.claims is None:
        raise BuildError(f"rule {rule.clause_id} is about claims, but there is no {CLAIMS}")
    return back_translation_parts(
        rule, inputs.catalog, inputs.inventory, inputs.calendars, inputs.claims
    )


def uses_claims(rule: AnyRule) -> bool:
    return isinstance(rule, EvidenceRule) and rule.evidence == CLAIMS_EVIDENCE


def _result(rule: AnyRule, store: Mapping[str, Signoff], inputs: Inputs) -> RuleResult:
    parts = _parts(rule, inputs)
    text, statement = parts.text, signed_statement(rule.clause_id, parts)
    signoff = store.get(rule.clause_id) or PendingSignoff(status="pending", back_translation=text)
    rule = rule.model_copy(update={"signoff": signoff})
    ids = tuple(policy_ids("".join(rule_policies(rule, inputs.calendars))))
    problem = _problem(rule, inputs, statement, parts.definitions)
    return RuleResult(rule, text, problem, ids, statement, parts.definitions)


def _parameters(results: tuple[RuleResult, ...]) -> dict[str, object]:
    ages = {r.rule.max_age.seconds for r in results if isinstance(r.rule, ApprovalRule)}
    return {"approval_max_age_seconds": min(ages, default=NO_APPROVAL_MAX_AGE_SECONDS)}


def _metadata(inputs: Inputs, results: tuple[RuleResult, ...]) -> dict[str, object]:
    """The manifest's ``sources`` and ``rules``; only signed-off rules ever reach this point."""
    keys = {} if inputs.keys is None else {MANIFEST_KEY: inputs.keys.manifest_entry()}
    definitions = {}
    if inputs.definitions is not None and any(r.definitions for r in results):
        signed = inputs.definitions.model_dump(mode="json", exclude={"back_translation"})
        text = definitions_text(inputs.catalog).encode("utf-8")
        definitions = {"definitions": {"signoff": signed | {"text_sha256": sha256_hex(text)}}}
    return {
        **keys,
        **definitions,
        "sources": dict(inputs.sources),
        "rules": {
            r.rule.clause_id: {
                "source": r.rule.source.model_dump(mode="json"),
                "parsed_by": r.rule.parsed_by,
                "policies": list(r.policy_ids),
                "signoff": r.rule.signoff.model_dump(mode="json", exclude={"back_translation"})
                | {"text_sha256": sha256_hex(r.text.encode("utf-8"))},
            }
            for r in results
        },
    }


def _bundle_files(inputs: Inputs, results: tuple[RuleResult, ...]) -> dict[str, bytes]:
    rules = emit_policies([r.rule for r in results], inputs.calendars)
    baseline = f"\n// ---- {BASELINE_NAME}, copied verbatim ----\n\n{inputs.baseline}"
    files = {
        POLICIES: (rules + baseline).encode("utf-8"),
        SCHEMA: emit_schema(inputs.catalog).encode("utf-8"),
        ENTITIES: emit_entities(inputs.inventory).encode("utf-8"),
        TOOLS: inputs.tools_yaml,
    }
    if inputs.claims_yaml is not None and any(uses_claims(r.rule) for r in results):
        files[CLAIMS] = inputs.claims_yaml  # only where a policy reads it: the loader's rule
    return files


def write_bundle(
    out: Path, inputs: Inputs, results: tuple[RuleResult, ...]
) -> tuple[str | None, tuple[CaseResult, ...]]:
    """Stage, seal and load the bundle and run its cases; move it to ``out`` only if all pass."""
    staging = out.with_name(f".{out.name}.tmp")
    shutil.rmtree(staging, ignore_errors=True)
    bundle, evidence = staging / "bundle", staging / "evidence"
    try:
        (evidence / "ir").mkdir(parents=True)
        bundle.mkdir()
        for name, data in _bundle_files(inputs, results).items():
            (bundle / name).write_bytes(data)
        bundle_sha256 = seal_bundle(bundle, _parameters(results), _metadata(inputs, results))
        loaded = load_bundle(bundle, bundle_sha256)
        expected = check_baseline(inputs.baseline) | {i for r in results for i in r.policy_ids}
        if set(loaded.annotations) != expected:
            raise BuildError(f"emitted policies {sorted(loaded.annotations)} != {sorted(expected)}")
        rules = [r.rule for r in results]
        cases = generate_cases(
            rules, inputs.catalog, inputs.inventory, inputs.calendars, inputs.claims
        )
        checked = run_cases(loaded, cases)
        if not all(result.passed for result in checked):
            return None, checked
        for rule in rules:
            ir = json.dumps(rule.model_dump(mode="json"), indent=2) + "\n"
            (evidence / "ir" / f"{rule.clause_id}.json").write_text(ir, encoding="utf-8")
        (evidence / CASES_NAME).write_text(cases_to_json(cases), encoding="utf-8")
        for source, target in ((bundle, out), (evidence, evidence_dir(out))):
            shutil.rmtree(target, ignore_errors=True)
            source.rename(target)
        return bundle_sha256, checked
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def parse(inputs: Inputs, clause: Clause) -> AnyRule | Refusal:
    """``clause`` parsed against the inputs' catalog, inventory, calendars and vocabulary."""
    return parse_clause(
        clause, inputs.catalog, inputs.inventory, inputs.calendars, lexicon=inputs.lexicon
    )


def _parse(inputs: Inputs) -> list[AnyRule | Refusal]:
    return [parse(inputs, c) for c in inputs.clauses]


def _removals(policies_dir: Path) -> dict[str, Removal]:
    try:
        return load_removals(policies_dir / REMOVALS_NAME)
    except ValueError as exc:
        raise BuildError(str(exc)) from exc


def _orphaned(inputs: Inputs, store: Mapping[str, Signoff], policies_dir: Path) -> tuple[str, ...]:
    """Signed clauses no longer in the runbook and not retired by a removal that verifies."""
    removals = _removals(policies_dir)
    gone = set(store) - {c.id for c in inputs.clauses}
    engineers = inputs.inventory.engineers
    return tuple(
        sorted(
            cid
            for cid in gone
            if removal_problem(removals.get(cid), store[cid], inputs.keys, engineers) is not None
        )
    )


def compile_runbook(root: Path, runbook: Path, policies_dir: Path, out: Path) -> BuildResult:
    """Compile ``runbook`` against the data files in ``policies_dir`` into the bundle ``out``."""
    inputs = load_inputs(root, runbook, policies_dir)
    check_baseline(inputs.baseline)
    parsed = _parse(inputs)
    refusals = tuple(p for p in parsed if isinstance(p, Refusal))
    store = load_signoffs(policies_dir / STORE_NAME)
    results = tuple(_result(r, store, inputs) for r in parsed if not isinstance(r, Refusal))
    blocking, warnings = overlap_problems(
        [r.rule for r in results], inputs.catalog, inputs.inventory
    )
    problems = (
        *validate_rules(r.rule for r in results),
        *blocking,
        *elevation_age_problems([r.rule for r in results], inputs.claims),
    )
    orphaned = _orphaned(inputs, store, policies_dir)
    blocked = refusals or problems or orphaned or any(r.problem for r in results)
    sha, cases = (None, ()) if blocked else write_bundle(out, inputs, results)
    return BuildResult(
        inputs.clauses, results, refusals, problems, cases, sha, orphaned, tuple(warnings)
    )


def elevation_age_problems(rules: list[AnyRule], claims: ClaimTable | None) -> tuple[Problem, ...]:
    """An authority claim backed by elevation must use the elevation rule's own window: the
    claims table cannot call an elevation current that the gateway would refuse, or the reverse."""
    windows = {r.max_age.seconds for r in rules if isinstance(r, ElevationRule)}
    if claims is None or not windows:
        return ()
    return tuple(
        Problem(
            code="conflicting_parameter",
            slot="elevation_max_age_seconds",
            message=f"The elevation rule and {CLAIMS} must use the same time window: claim "
            f"{claim_id} in {CLAIMS} counts an elevation as current for "
            f"{durations([row.elevation_max_age_seconds])}, but the elevation rule allows "
            f"{durations(sorted(windows))}, so a status post could claim an elevation the "
            "gateway already refuses (or the reverse). Change the rule's 'less than <N> <unit> "
            f"ago' or elevation_max_age_seconds in {CLAIMS} so they agree",
        )
        for claim_id, row in claims.items()
        if row.elevation_max_age_seconds is not None and {row.elevation_max_age_seconds} != windows
    )


def check_bundle(
    root: Path, runbook: Path, policies_dir: Path, directory: Path, pin: str | None
) -> tuple[CaseResult, ...]:
    """Regenerate the cases from the input files the bundle's manifest pins; run them on it."""
    manifest = json.loads((directory / MANIFEST).read_bytes())
    bundle = load_bundle(directory, pin or sha256_json(manifest))
    recorded = manifest.get("sources")
    if sha256_json(manifest) != bundle.sha256 or not isinstance(recorded, dict):
        raise BuildError("the manifest records no sources to regenerate the cases from")
    inputs = load_inputs(root, runbook, policies_dir)
    names = {*recorded, *inputs.sources}
    changed = sorted(n for n in names if recorded.get(n) != inputs.sources.get(n))
    if changed:
        raise BuildError(f"the bundle was not built from these files: {changed}")
    parsed = _parse(inputs)
    refused = [p.clause_id for p in parsed if isinstance(p, Refusal)]
    if refused:
        raise BuildError(f"clauses no longer parse: {refused}")
    rules = [p for p in parsed if not isinstance(p, Refusal)]
    return run_cases(
        bundle,
        generate_cases(rules, inputs.catalog, inputs.inventory, inputs.calendars, inputs.claims),
    )


def compile_preview(
    root: Path, runbook: Path, policies_dir: Path, clause_id: str
) -> tuple[Clause, RuleResult]:
    """One clause as the build sees it today: the clause as written, and its text, statement
    and sign-off problem."""
    inputs = load_inputs(root, runbook, policies_dir)
    clause = next((c for c in inputs.clauses if c.id == clause_id), None)
    if clause is None:
        raise BuildError(f"no clause {clause_id!r} in {_relative(runbook, root)}")
    rule = parse(inputs, clause)
    if isinstance(rule, Refusal):
        raise BuildError(f"clause {clause_id} does not parse:\n{rule.render()}")
    return clause, _result(rule, load_signoffs(policies_dir / STORE_NAME), inputs)


@dataclass(frozen=True)
class Signed:
    clause: Clause
    text: str  # the whole back-translation
    statement: str  # what was signed: its head, and the detail by hash


def sign_clause(
    root: Path,
    runbook: Path,
    policies_dir: Path,
    clause_id: str,
    signer: str,
    signed_at: str,
    key: Path | None = None,
) -> Signed:
    """Sign the clause's current statement with ``signer``'s private key (``key``, else
    ``$CLAUSEWALL_SIGNING_KEY``, else the lab key of a lab key file) and record it."""
    inputs = load_inputs(root, runbook, policies_dir)
    clause = next((c for c in inputs.clauses if c.id == clause_id), None)
    if clause is None:
        raise BuildError(f"no clause {clause_id!r} in {_relative(runbook, root)}")
    if signer not in inputs.inventory.engineers:
        raise BuildError(f"{signer!r} is not an engineer in the inventory")
    if inputs.keys is None:
        raise BuildError(f"no {KEYS_FILE} in {policies_dir}: no key to sign with")
    rule = parse(inputs, clause)
    if isinstance(rule, Refusal):
        raise BuildError(f"clause {clause_id} does not parse; nothing to sign:\n{rule.render()}")
    parts = _parts(rule, inputs)
    statement = signed_statement(clause_id, parts)
    unsigned = Signoff(
        status="approved", back_translation=parts.text, signed_by=signer, signed_at=signed_at
    )
    digest = statement_sha256(statement)
    try:
        private = signing_key(signer, inputs.keys, key)
    except SigningError as exc:
        raise BuildError(str(exc)) from exc
    record = sign(private, payload_for(rule, unsigned, digest))
    signoff = unsigned.model_copy(
        update={"statement_sha256": digest, "signature": signature_record(record)}
    )
    record_signoff(policies_dir / STORE_NAME, clause_id, signoff)
    return Signed(clause, parts.text, statement)


def definitions_preview(root: Path, runbook: Path, policies_dir: Path) -> tuple[str, str | None]:
    """Today's shared definitions and what stops their sign-off from counting (None: signed)."""
    inputs = load_inputs(root, runbook, policies_dir)
    problem = definitions_problem(
        inputs.definitions, inputs.catalog, inputs.keys, inputs.inventory.engineers
    )
    return definitions_text(inputs.catalog), problem


def sign_definitions(
    root: Path,
    runbook: Path,
    policies_dir: Path,
    signer: str,
    signed_at: str,
    key: Path | None = None,
) -> str:
    """Sign today's shared definitions (``clausewall.compiler.definitions``) once for the policy
    set, with ``signer``'s private key, and record it; returns the text signed."""
    inputs = load_inputs(root, runbook, policies_dir)
    if signer not in inputs.inventory.engineers:
        raise BuildError(f"{signer!r} is not an engineer in the inventory")
    if inputs.keys is None:
        raise BuildError(f"no {KEYS_FILE} in {policies_dir}: no key to sign with")
    text = definitions_text(inputs.catalog)
    digest = statement_sha256(text)
    unsigned = Signoff(
        status="approved", back_translation=text, signed_by=signer, signed_at=signed_at
    )
    try:
        private = signing_key(signer, inputs.keys, key)
    except SigningError as exc:
        raise BuildError(str(exc)) from exc
    record = sign(private, definitions_payload_for(unsigned, digest))
    signoff = unsigned.model_copy(
        update={"statement_sha256": digest, "signature": signature_record(record)}
    )
    record_definitions_signoff(policies_dir / DEFINITIONS_FILE, signoff)
    return text


def remove_signoff(
    root: Path,
    runbook: Path,
    policies_dir: Path,
    clause_id: str,
    engineer: str,
    removed_at: str | None = None,
    key: Path | None = None,
) -> None:
    """Retire a deleted clause on purpose, once it is out of the runbook: sign a removal of its
    exact stored sign-off with ``engineer``'s key (as ``sign_clause`` does) and record it in
    ``signoff-removals.json``. The sign-off stays in the store as the record of what was retired;
    the build accepts its absence from the runbook only while this removal verifies."""
    inputs = load_inputs(root, runbook, policies_dir)
    if engineer not in inputs.inventory.engineers:
        raise BuildError(f"{engineer!r} is not an engineer in the inventory")
    if any(c.id == clause_id for c in inputs.clauses):
        raise BuildError(f"clause {clause_id} is still in {_relative(runbook, root)}")
    signoff = load_signoffs(policies_dir / STORE_NAME).get(clause_id)
    if signoff is None:
        raise BuildError(f"no sign-off of {clause_id!r} to remove")
    if inputs.keys is None:
        raise BuildError(f"no {KEYS_FILE} in {policies_dir}: no key to sign the removal with")
    when = removed_at or utc_text(datetime.now(UTC))
    digest = signoff_sha256(signoff)
    try:
        private = signing_key(engineer, inputs.keys, key)
    except SigningError as exc:
        raise BuildError(str(exc)) from exc
    record = sign(private, removal_payload(clause_id, engineer, when, digest))
    record_removal(policies_dir / REMOVALS_NAME, Removal(clause_id, engineer, when, digest, record))
