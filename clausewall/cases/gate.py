"""The last gate of ``clausewall compile``: no bundle is written unless its own cases pass.

The compiler (``clausewall.compiler.build``) turns the runbook into a reviewed draft and stages a
sealed bundle, without the gateway. Here the cases generated from the same rules run against that
staged bundle on the gateway's own decision code. Only if every case passes does it replace
``out``, with the IR and the cases beside it in ``<out>.evidence`` (outside the hash).
``check_bundle`` runs the same cases on a bundle already written (``clausewall test-bundle``).
"""

import json
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from clausewall.bundle import MANIFEST, Bundle, load_bundle
from clausewall.canonical import sha256_json
from clausewall.cases import CaseResult, cases_to_json, generate_cases, run_cases
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.build import (
    BuildError,
    Inputs,
    RuleResult,
    draft_rules,
    load_inputs,
    parse_all,
    stage_bundle,
)
from clausewall.compiler.clauses import Clause
from clausewall.compiler.ir import AnyRule
from clausewall.compiler.validate import Problem

CASES_NAME = "cases.json"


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
    ignored: tuple[str, ...] = ()  # "file:line: text" of rules-section prose no rule holds

    @property
    def unsigned(self) -> tuple[RuleResult, ...]:
        return tuple(result for result in self.rules if result.problem is not None)


def evidence_dir(out: Path) -> Path:
    """Where the IR and the cases of the bundle ``out`` are written: a sibling directory."""
    return out.with_name(f"{out.name}.evidence")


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
        loaded = stage_bundle(bundle, inputs, results)
        rules = [r.rule for r in results]
        cases, checked = _run(loaded, rules, inputs)
        if not all(result.passed for result in checked):
            return None, checked
        for rule in rules:
            ir = json.dumps(rule.model_dump(mode="json"), indent=2) + "\n"
            (evidence / "ir" / f"{rule.clause_id}.json").write_text(ir, encoding="utf-8")
        (evidence / CASES_NAME).write_text(cases, encoding="utf-8")
        for source, target in ((bundle, out), (evidence, evidence_dir(out))):
            shutil.rmtree(target, ignore_errors=True)
            source.rename(target)
        return loaded.sha256, checked
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _run(
    bundle: Bundle, rules: Sequence[AnyRule], inputs: Inputs
) -> tuple[str, tuple[CaseResult, ...]]:
    """The cases generated from ``rules``, as stored, and their results on ``bundle``."""
    cases = generate_cases(rules, inputs.catalog, inputs.inventory, inputs.calendars, inputs.claims)
    return cases_to_json(cases), run_cases(bundle, cases)


def compile_runbook(root: Path, runbook: Path, policies_dir: Path, out: Path) -> BuildResult:
    """Compile ``runbook`` against the data files in ``policies_dir`` into the bundle ``out``."""
    inputs = load_inputs(root, runbook, policies_dir)
    draft = draft_rules(inputs, policies_dir)
    sha, cases = (None, ()) if draft.blocked else write_bundle(out, inputs, draft.rules)
    return BuildResult(
        inputs.clauses,
        draft.rules,
        draft.refusals,
        draft.problems,
        cases,
        sha,
        draft.orphaned,
        draft.warnings,
        inputs.ignored,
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
    parsed = parse_all(inputs)
    refused = [p.clause_id for p in parsed if isinstance(p, Refusal)]
    if refused:
        raise BuildError(f"clauses no longer parse: {refused}")
    rules = [p for p in parsed if not isinstance(p, Refusal)]
    return _run(bundle, rules, inputs)[1]
