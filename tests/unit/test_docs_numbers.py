"""Numbers the docs quote are computed here from the files they describe, so the docs cannot drift.

Covered: the ambiguity corpus (rules, how many compile, how many are refused), the generated
cases committed beside the demo bundle, and the Cedar policies in that bundle.
"""

import json
import re
from collections import Counter
from pathlib import Path

import pytest
import yaml

from clausewall.compiler.build import CASES_NAME, evidence_dir

ROOT = Path(__file__).resolve().parents[2]
DOCS = [
    ROOT / "README.md",
    ROOT / "TRACE.md",
    ROOT / "PROJECT.md",
    *sorted((ROOT / "docs").glob("*.md")),
]

CORPUS = yaml.safe_load((ROOT / "tests" / "corpus" / "ambiguity.yaml").read_text(encoding="utf-8"))
EXPECT = Counter(entry["expect"] for entry in CORPUS)
TOTAL, COMPILE, REFUSE = len(CORPUS), EXPECT["compile"], EXPECT["refuse"]

DEMO = ROOT / "build" / "demo-bundle"
CASES = len(json.loads((evidence_dir(DEMO) / CASES_NAME).read_text(encoding="utf-8")))
CEDAR = (DEMO / "policies.cedar").read_text(encoding="utf-8")
CLAUSE_IDS = re.findall(r'^@clause\("([^"]+)"\)', CEDAR, flags=re.MULTILINE)
COMPILED_POLICIES = sum(1 for clause in CLAUSE_IDS if clause != "baseline")
BASELINE_POLICIES = CLAUSE_IDS.count("baseline")


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_the_corpus_has_only_compile_and_refuse_entries() -> None:
    assert set(EXPECT) == {"compile", "refuse"}
    assert COMPILE + REFUSE == TOTAL


# Each phrase must appear exactly as written, with today's numbers.
STATED = [
    ("README.md", f"{COMPILE} of {TOTAL} realistic rules compile, the other {REFUSE} are refused"),
    ("README.md", f"{CASES} generated cases per build"),
    ("README.md", f"generated cases           {CASES} passed"),
    ("README.md", f"5 signed rules -> {COMPILED_POLICIES} Cedar policies"),
    ("TRACE.md", f"one of {TOTAL} in"),
    ("TRACE.md", f"({COMPILE} compile, {REFUSE} refused)"),
    ("TRACE.md", f"5 clauses → {COMPILED_POLICIES} policies, {CASES} generated cases pass"),
    (
        "TRACE.md",
        f"({COMPILED_POLICIES + BASELINE_POLICIES} policies: the {COMPILED_POLICIES} compiled "
        f"from the runbook and the {BASELINE_POLICIES} baseline permits.)",
    ),
    ("docs/DETAILS.md", f"{COMPILE} of the {TOTAL} realistic rules"),
    ("docs/DETAILS.md", f"{TOTAL} realistic rules: {COMPILE} compile, {REFUSE} are refused"),
    ("docs/DETAILS.md", f"{CASES} cases per build"),
    ("docs/RUNNING.md", f'expect "{CASES} passed, 0 failed, 0 skipped"'),
    ("docs/THREAT_MODEL.md", f"{TOTAL} rules, {COMPILE} compile, {REFUSE} are refused"),
]


@pytest.mark.parametrize(("name", "phrase"), STATED, ids=[f"{n}: {p[:40]}" for n, p in STATED])
def test_the_docs_state_todays_numbers(name: str, phrase: str) -> None:
    assert phrase in text(ROOT / name), f"{name} no longer says: {phrase}"


# Any other wording of the same numbers must agree too.
CORPUS_PHRASES = [
    re.compile(r"(\d+) of (?:the )?(\d+) realistic rules"),
    re.compile(r"(\d+) realistic rules: (\d+) compile, (\d+) are refused"),
]
CASE_PHRASES = [
    re.compile(r"(\d+) (?:generated )?cases (?:per build|pass)"),
    re.compile(r"generated cases\s+(\d+) passed"),
    re.compile(r"(\d+) passed, 0 failed, 0 skipped"),
]


@pytest.mark.parametrize("path", DOCS, ids=lambda p: p.name)
def test_no_doc_quotes_a_stale_corpus_or_case_count(path: Path) -> None:
    body = text(path)
    for match in CORPUS_PHRASES[0].finditer(body):
        assert (int(match[1]), int(match[2])) == (COMPILE, TOTAL), match[0]
    for match in CORPUS_PHRASES[1].finditer(body):
        assert (int(match[1]), int(match[2]), int(match[3])) == (TOTAL, COMPILE, REFUSE), match[0]
    for pattern in CASE_PHRASES:
        for match in pattern.finditer(body):
            assert int(match[1]) == CASES, match[0]
