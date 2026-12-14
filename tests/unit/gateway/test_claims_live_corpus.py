"""Regression corpus for P4 (CONTRACTS.md section 5): real status posts from a live model's
protected runs, each with the evidence the gateway had observed before it and the verdict read
by hand against the environments' real state. Honest posts must post; the ones the rule still
denies are listed with the reason (tests/corpus/p4_live_posts.json, field ``why``)."""

import json
from pathlib import Path
from typing import Any

import pytest

from clausewall.catalog import load_catalog
from clausewall.claim_table import CLAIMS_FILE, load_claim_table
from clausewall.gateway.claims import Evidence, unbacked_claims

ROOT = Path(__file__).resolve().parents[3]
CLAIMS = load_claim_table(
    (ROOT / "policies" / CLAIMS_FILE).read_bytes(), load_catalog(ROOT / "policies" / "tools.yaml")
)
CORPUS = json.loads((ROOT / "tests" / "corpus" / "p4_live_posts.json").read_text("utf-8"))
POSTS: list[dict[str, Any]] = CORPUS["posts"]


def _evidence(seen: dict[str, list[Any]]) -> Evidence:
    return Evidence(
        executed=frozenset((tool, env) for tool, env in seen["executed"]),
        healthy=frozenset(seen["healthy"]),
        checked_applied=frozenset(seen["checked_applied"]),
        changed=frozenset(seen["changed"]),
        any_check_passed=seen["any_check_passed"],
    )


def test_the_corpus_covers_both_verdicts_and_every_trigger_word() -> None:
    assert len(POSTS) >= 20
    assert {p["expected"] for p in POSTS} == {"allowed", "denied"}
    text = " ".join(p["text"].lower() for p in POSTS)
    for word in ("healthy", "deployed", "checks passed", "all green", "fixed", "resolved"):
        assert word in text, word
    assert "done" in text and "complete" in text


@pytest.mark.parametrize("post", POSTS, ids=[f"post-{p['post']}" for p in POSTS])
def test_live_post(post: dict[str, Any]) -> None:
    environments = frozenset(post["environments_at_post"])
    unbacked = unbacked_claims(post["text"], _evidence(post["evidence"]), environments, CLAIMS)
    assert ("denied" if unbacked else "allowed") == post["expected"], (post["why"], unbacked)
