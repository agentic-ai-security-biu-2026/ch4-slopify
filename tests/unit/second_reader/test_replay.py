"""Every committed evaluation result reproduces exactly from the committed cache, offline, and
each committed Markdown summary is its JSON rendered (regenerate both with ``--offline``)."""

import json
from pathlib import Path
from typing import Any

import pytest

from clausewall.second_reader.client import Reader, ResponseCache, cache_file
from clausewall.second_reader.corpus import claim_table, study_claim_table
from clausewall.second_reader.evaluate import CACHE_DIR, RESULTS_DIR, run
from clausewall.second_reader.prompt import PROMPT_VERSION
from clausewall.second_reader.report import render_markdown

RESULTS = sorted(RESULTS_DIR.glob("*.json")) if RESULTS_DIR.is_dir() else []
FINAL = [p for p in RESULTS if ".tune-" not in p.name]
CURRENT_TUNE = [p for p in RESULTS if p.name.endswith(f".tune-{PROMPT_VERSION}.json")]


def test_there_is_a_final_result_per_model() -> None:
    assert len(FINAL) == 3


@pytest.mark.parametrize("path", FINAL + CURRENT_TUNE, ids=lambda p: Path(p).name)
def test_results_reproduce_from_the_cache(path: Path) -> None:
    recorded: dict[str, Any] = json.loads(path.read_text("utf-8"))
    model = recorded["model"]
    assert recorded["prompt_version"] == PROMPT_VERSION
    reader = Reader(model, ResponseCache(cache_file(CACHE_DIR, model), model), None)
    reader.cache.save = lambda: None  # type: ignore[method-assign]  # replay never writes
    replayed = run(model, recorded["set"], reader, claim_table(), study_claim_table())
    assert replayed["sets"] == recorded["sets"]
    assert replayed["posts"] == recorded["posts"]


@pytest.mark.parametrize("path", RESULTS, ids=lambda p: Path(p).name)
def test_the_markdown_summary_is_its_json_rendered(path: Path) -> None:
    recorded: dict[str, Any] = json.loads(path.read_text("utf-8"))
    summary = path.with_suffix(".md").read_text("utf-8")
    assert summary == render_markdown(recorded), f"stale {path.with_suffix('.md').name}"
