"""The committed cases (written by `clausewall compile` beside the demo bundle) pass everywhere.

The drift test regenerates them from the hand-written golden IR, so the compiler's own IR and the
independent reference must still mean the same thing. Rebuild: ``clausewall compile``.
"""

import json
from pathlib import Path

import pytest

from clausewall.bundle import MANIFEST, load_bundle
from clausewall.canonical import sha256_json
from clausewall.compiler.build import CASES_NAME, evidence_dir
from clausewall.compiler.cases import (
    cases_from_json,
    cases_to_json,
    generate_cases,
    load_inputs,
    render_results,
    run_cases,
)

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "build" / "demo-bundle"
CASES = evidence_dir(DEMO) / CASES_NAME
BUNDLES = {"golden": ROOT / "tests" / "golden" / "bundle", "demo": DEMO}


def test_committed_cases_match_the_golden_ir() -> None:
    golden = generate_cases(*load_inputs(ROOT / "tests/golden/ir", ROOT / "policies"))
    assert CASES.read_text(encoding="utf-8") == cases_to_json(golden)


@pytest.mark.parametrize("name", sorted(BUNDLES))
def test_every_case_passes(name: str) -> None:
    directory = BUNDLES[name]
    pin = sha256_json(json.loads((directory / MANIFEST).read_text(encoding="utf-8")))
    results = run_cases(load_bundle(directory, pin), cases_from_json(CASES.read_text()))
    assert all(result.passed for result in results), render_results(results)
