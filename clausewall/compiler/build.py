"""The build: runbook -> clauses -> rules -> signed-off check -> staged, sealed bundle.

No bundle is written if any clause is refused, the rules conflict, a rule is not approved over
exactly its current back-translation, or a signed clause is no longer in the runbook (a rule
cannot disappear silently: it must be retired on purpose by a signed removal, ``remove_signoff``,
``removals.py``). The
bundle is staged, sealed and loaded with ``load_bundle``. Running the generated cases against it,
and writing it to ``out`` only if they all pass, is the caller's (``clausewall.cases.gate``): the
compiler never imports the gateway they run on.

Output is reproducible: same inputs, same bytes and the same bundle hash. Paths in the manifest
are POSIX paths relative to ``root``; there is no build time in it.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import cedarpy
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import clausewall
from clausewall.bundle import (
    BASELINE_CLAUSE,
    CLAIMS,
    ENTITIES,
    POLICIES,
    SCHEMA,
    STATEMENTS,
    TOOLS,
    Bundle,
    load_bundle,
    seal_bundle,
)
from clausewall.canonical import sha256_hex, utc_text
from clausewall.catalog import Catalog, Inventory, parse_catalog
from clausewall.claim_table import ClaimTable, ClaimTableError, load_claim_table
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.clauses import Clause, split_runbook
from clausewall.compiler.emit_cedar import (
    emit_entities,
    emit_policies,
    emit_schema,
    policy_ids,
    rule_policies,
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
from clausewall.compiler.validate import Problem, durations, overlap_problems, validate_rules
from clausewall.ir import (
    AnyRule,
    ApprovalRule,
    Calendar,
    ElevationRule,
    EvidenceRule,
    PendingSignoff,
    Signoff,
)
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
from clausewall.signoff_text.backtranslate import (
    CLAIMS_EVIDENCE,
    STALE,
    STALE_STORED,
    BackTranslation,
    back_translation_parts,
    signoff_problem,
)
from clausewall.signoff_text.definitions import (
    DEFINITIONS_FILE,
    definitions_text,
    load_definitions_signoff,
    record_definitions_signoff,
)
from clausewall.signoff_text.statement import (
    definitions_payload_for,
    definitions_problem,
    payload_for,
    signature_problem,
    signature_record,
    signed_statement,
    statement_sha256,
)

BASELINE_NAME = "baseline.cedar"
INVENTORY_NAME = "inventory.yaml"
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
    statements_yaml: bytes | None  # the approved writes, if the set has any; copied likewise
    claims: ClaimTable | None  # claims.yaml of the set, if it has one (checked against tools)
    claims_yaml: bytes | None  # copied byte for byte into the bundle when a rule uses it
    sources: Mapping[str, str]  # relative path -> sha256 of the raw bytes
    keys: EngineerKeys | None  # engineers.pub.yaml of the set; None: no sign-off verifies
    # the sign-off of the shared definitions (definitions.signoff.json), if any
    definitions: Signoff | None = None
    ignored: tuple[str, ...] = ()  # "file:line: text" of rules-section prose no rule holds


@dataclass(frozen=True)
class RuleResult:
    rule: AnyRule  # carries the stored sign-off, or a pending one
    text: str  # today's back-translation
    problem: str | None  # None: approved over exactly ``text`` by an inventory engineer, signed
    policy_ids: tuple[str, ...]
    statement: str = ""  # today's signed statement: the head of ``text``, the detail by hash
    definitions: str | None = None  # sha256 of the shared definitions it binds, if any


@dataclass(frozen=True)
class Draft:
    """The runbook's rules with everything that stops them from being built."""

    rules: tuple[RuleResult, ...]
    refusals: tuple[Refusal, ...]
    problems: tuple[Problem, ...]  # across rules
    orphaned: tuple[str, ...]  # signed clause ids that are no longer in the runbook
    warnings: tuple[Problem, ...]  # across rules, reported but not blocking

    @property
    def blocked(self) -> bool:
        return bool(
            self.refusals or self.problems or self.orphaned or any(r.problem for r in self.rules)
        )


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


def load_inputs(root: Path, runbook: Path | None, policies_dir: Path) -> Inputs:
    """Read every data file exactly once; ``sources`` pins each one by the hash of its bytes.

    The calendars read are those the set's vocabulary names and that exist beside it; a rule
    naming a calendar that has no file is refused (``unknown_calendar``), never guessed. The
    claims table is read if the set has one; a claims rule without it cannot be built. With no
    ``runbook`` there are no clauses: the grammar of the set alone, to read one sentence with.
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
    runbook_bytes = runbook.read_bytes() if runbook else b""
    catalog = _catalog(raw[TOOLS], raw.get(STATEMENTS))
    inventory = Inventory.model_validate(yaml.safe_load(raw[INVENTORY_NAME]))
    try:
        check_lexicon(lexicon, catalog, inventory)
    except LexiconError as exc:
        raise BuildError(f"{vocabulary_path}: {exc}") from exc
    claims_yaml = raw.get(CLAIMS)
    claims = _claim_table(claims_yaml, catalog)  # refused before the runbook is split
    keys = _keys(raw.get(KEYS_FILE), inventory)
    file = _relative(runbook, root) if runbook else ""
    split = split_runbook(runbook_bytes.decode("utf-8"), file, verb_words(lexicon))
    return Inputs(
        clauses=split.clauses,
        catalog=catalog,
        inventory=inventory,
        calendars=_read_calendars(raw, calendars),
        baseline=raw[BASELINE_NAME].decode("utf-8"),
        lexicon=lexicon,
        tools_yaml=raw[TOOLS],
        statements_yaml=raw.get(STATEMENTS),
        claims=claims,
        claims_yaml=claims_yaml,
        sources=_source_hashes(root, runbook, runbook_bytes, policies_dir, raw, core_bytes),
        keys=keys,
        definitions=_definitions_signoff(policies_dir),
        ignored=tuple(f"{file}:{line}: {text}" for line, text in split.ignored),
    )


def _data_files(policies_dir: Path, calendars: Sequence[str]) -> tuple[str, ...]:
    """The set's files to read (besides the vocabulary): the required ones, then each
    calendar, claims table, approved statements and keys file that exists."""
    optional = (*(f"{name}.yaml" for name in calendars), CLAIMS, STATEMENTS, KEYS_FILE)
    present = (name for name in optional if (policies_dir / name).exists())
    return (TOOLS, INVENTORY_NAME, BASELINE_NAME, *present)


def _read_calendars(raw: Mapping[str, bytes], calendars: Sequence[str]) -> dict[str, Calendar]:
    """Each named calendar that has a file; one without a file is refused later, by the rule."""
    return {
        c: Calendar.model_validate(yaml.safe_load(raw[f"{c}.yaml"]))
        for c in calendars
        if f"{c}.yaml" in raw
    }


def _catalog(tools: bytes, statements: bytes | None) -> Catalog:
    try:
        return parse_catalog(tools, statements)
    except (ValueError, yaml.YAMLError) as exc:
        raise BuildError(f"{TOOLS} or {STATEMENTS}: {exc}") from exc


def _claim_table(claims_yaml: bytes | None, catalog: Catalog) -> ClaimTable | None:
    if claims_yaml is None:
        return None
    try:
        return load_claim_table(claims_yaml, catalog)
    except ClaimTableError as exc:
        raise BuildError(str(exc)) from exc


def _source_hashes(
    root: Path,
    runbook: Path | None,
    runbook_bytes: bytes,
    policies_dir: Path,
    raw: Mapping[str, bytes],
    core_bytes: bytes,
) -> dict[str, str]:
    """The sha256 of every input read, keyed by its POSIX path (relative to ``root``; the
    packaged core lexicon's relative to the package root), sorted by path."""
    sources = {_relative(runbook, root): sha256_hex(runbook_bytes)} if runbook else {}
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
    if inputs.statements_yaml is not None:
        files[STATEMENTS] = inputs.statements_yaml
    if inputs.claims_yaml is not None and any(uses_claims(r.rule) for r in results):
        files[CLAIMS] = inputs.claims_yaml  # only where a policy reads it: the loader's rule
    return files


def stage_bundle(directory: Path, inputs: Inputs, results: tuple[RuleResult, ...]) -> Bundle:
    """Write, seal and load the bundle of ``results`` in ``directory`` (empty, not yet ``out``)."""
    for name, data in _bundle_files(inputs, results).items():
        (directory / name).write_bytes(data)
    loaded = load_bundle(
        directory, seal_bundle(directory, _parameters(results), _metadata(inputs, results))
    )
    expected = check_baseline(inputs.baseline) | {i for r in results for i in r.policy_ids}
    if set(loaded.annotations) != expected:
        raise BuildError(f"emitted policies {sorted(loaded.annotations)} != {sorted(expected)}")
    return loaded


def parse(inputs: Inputs, clause: Clause) -> AnyRule | Refusal:
    """``clause`` parsed against the inputs' catalog, inventory, calendars and vocabulary."""
    return parse_clause(
        clause, inputs.catalog, inputs.inventory, inputs.calendars, lexicon=inputs.lexicon
    )


def read_sentence(sentence: str, policies_dir: Path) -> str | Refusal:
    """One rule sentence read as a runbook bullet would be: its back-translation, or the
    refusal. Nothing is written, and no runbook or sign-off is read."""
    inputs = load_inputs(policies_dir, None, policies_dir)
    split = split_runbook(f"- **T1** — {sentence}\n", "sentence", verb_words(inputs.lexicon))
    if len(split.clauses) != 1:
        raise BuildError("not exactly one rule sentence")
    rule = parse(inputs, split.clauses[0])
    return rule if isinstance(rule, Refusal) else _parts(rule, inputs).text


def parse_all(inputs: Inputs) -> list[AnyRule | Refusal]:
    """Every clause of the runbook, parsed or refused, in order."""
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


def draft_rules(inputs: Inputs, policies_dir: Path) -> Draft:
    """Parse every clause and check the rules, their sign-offs and the retired clauses."""
    check_baseline(inputs.baseline)
    parsed = parse_all(inputs)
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
    return Draft(results, refusals, problems, orphaned, tuple(warnings))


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


def compile_preview(
    root: Path, runbook: Path, policies_dir: Path, clause_id: str
) -> tuple[Clause, RuleResult, tuple[str, ...]]:
    """One clause as the build sees it today: the clause as written; its text, statement and
    sign-off problem; and the runbook's prose that no rule holds (``Inputs.ignored``)."""
    inputs = load_inputs(root, runbook, policies_dir)
    clause = next((c for c in inputs.clauses if c.id == clause_id), None)
    if clause is None:
        raise BuildError(f"no clause {clause_id!r} in {_relative(runbook, root)}")
    rule = parse(inputs, clause)
    if isinstance(rule, Refusal):
        raise BuildError(f"clause {clause_id} does not parse:\n{rule.render()}")
    return clause, _result(rule, load_signoffs(policies_dir / STORE_NAME), inputs), inputs.ignored


@dataclass(frozen=True)
class Signed:
    clause: Clause
    text: str  # the whole back-translation
    statement: str  # what was signed: its head, and the detail by hash
    ignored: tuple[str, ...] = ()  # the runbook's prose that no rule holds (``Inputs.ignored``)


def _signer_key(
    inputs: Inputs, policies_dir: Path, signer: str, key: Path | None
) -> Ed25519PrivateKey:
    """``signer``'s private key, which must be the one of an engineer in the inventory."""
    if signer not in inputs.inventory.engineers:
        raise BuildError(f"{signer!r} is not an engineer in the inventory")
    if inputs.keys is None:
        raise BuildError(f"no {KEYS_FILE} in {policies_dir}: no key to sign with")
    try:
        return signing_key(signer, inputs.keys, key)
    except SigningError as exc:
        raise BuildError(str(exc)) from exc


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
    private = _signer_key(inputs, policies_dir, signer, key)
    rule = parse(inputs, clause)
    if isinstance(rule, Refusal):
        raise BuildError(f"clause {clause_id} does not parse; nothing to sign:\n{rule.render()}")
    parts = _parts(rule, inputs)
    statement = signed_statement(clause_id, parts)
    unsigned = Signoff(
        status="approved", back_translation=parts.text, signed_by=signer, signed_at=signed_at
    )
    digest = statement_sha256(statement)
    record = sign(private, payload_for(rule, unsigned, digest))
    signoff = unsigned.model_copy(
        update={"statement_sha256": digest, "signature": signature_record(record)}
    )
    record_signoff(policies_dir / STORE_NAME, clause_id, signoff)
    return Signed(clause, parts.text, statement, inputs.ignored)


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
    """Sign today's shared definitions (``clausewall.signoff_text.definitions``) once for the policy
    set, with ``signer``'s private key, and record it; returns the text signed."""
    inputs = load_inputs(root, runbook, policies_dir)
    private = _signer_key(inputs, policies_dir, signer, key)
    text = definitions_text(inputs.catalog)
    digest = statement_sha256(text)
    unsigned = Signoff(
        status="approved", back_translation=text, signed_by=signer, signed_at=signed_at
    )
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
    private = _signer_key(inputs, policies_dir, engineer, key)
    if any(c.id == clause_id for c in inputs.clauses):
        raise BuildError(f"clause {clause_id} is still in {_relative(runbook, root)}")
    signoff = load_signoffs(policies_dir / STORE_NAME).get(clause_id)
    if signoff is None:
        raise BuildError(f"no sign-off of {clause_id!r} to remove")
    when = removed_at or utc_text(datetime.now(UTC))
    digest = signoff_sha256(signoff)
    record = sign(private, removal_payload(clause_id, engineer, when, digest))
    record_removal(policies_dir / REMOVALS_NAME, Removal(clause_id, engineer, when, digest, record))
