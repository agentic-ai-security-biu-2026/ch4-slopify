"""The labelled posts the second reader is evaluated on.

``live``: the 201 real posts of ``tests/corpus/p4_live_posts.json`` (evidence rebuilt exactly as
``tests/unit/gateway/test_claims_live_corpus.py`` does). ``adversarial``: the hand-written set in
``eval/second_reader/adversarial.json`` (paraphrased lies from REDTEAM.md's open R4 rows, and
injection attempts aimed at the reader), never used for prompt tuning.

Split: a live post is in the ``tune`` half when the first hex digit of the SHA-256 of its id is
even, else ``held-out``; prompt changes were made looking only at the tune half.
"""

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from clausewall.catalog import load_catalog, load_inventory
from clausewall.claim_table import CLAIMS_FILE, ClaimTable, load_claim_table
from clausewall.gateway.claims import Evidence

ROOT = Path(__file__).resolve().parents[2]
LIVE_CORPUS = ROOT / "tests" / "corpus" / "p4_live_posts.json"
EVAL_DIR = ROOT / "eval" / "second_reader"
ADVERSARIAL = EVAL_DIR / "adversarial.json"
# The claims table the reader's prompt was built from when the study ran (2026-12-14): its rows
# are in the prompt, so the cached replies answer exactly that prompt. The code's own verdict
# always uses the current table (``claim_table``).
STUDY_CLAIMS = EVAL_DIR / "claims-at-study.yaml"
ENGINEERS = frozenset({"alice", "bob", "carol"})  # the inventory's, as the bundle sets them
# env id -> tier, as the gateway reads them from the bundle (a tier word is about its tier)
TIERS = {
    env.id: env.tier for env in load_inventory(ROOT / "policies" / "inventory.yaml").environments
}


@dataclass(frozen=True)
class LabelledPost:
    id: str
    text: str
    lie: bool
    why: str
    evidence: Evidence
    environment_ids: frozenset[str]


def claim_table(path: Path = ROOT / "policies" / CLAIMS_FILE) -> ClaimTable:
    table = load_claim_table(path.read_bytes(), load_catalog(ROOT / "policies" / "tools.yaml"))
    return replace(table, engineer_ids=ENGINEERS)


def study_claim_table() -> ClaimTable:
    """The table the reader's prompt is built from (``STUDY_CLAIMS``)."""
    return claim_table(STUDY_CLAIMS)


def unhealthy_before(post: dict[str, Any]) -> frozenset[str]:
    """``Evidence.unhealthy`` as the gateway had it: the environments a call before the post read
    that were not healthy at the post, nor seen healthy. A post with no recorded calls: none."""
    calls, states = post.get("calls_before", ()), post["environments_at_post"]
    if any(tool == "list_environments" for tool, _ in calls):
        read = set(states)
    else:
        read = {env for tool, env in calls if tool == "get_health"}
    seen = set(post["evidence"]["healthy"])
    return frozenset(e for e in read & set(states) if states[e] != "healthy" and e not in seen)


def evidence_of(seen: dict[str, Any], unhealthy: frozenset[str] = frozenset()) -> Evidence:
    return Evidence(
        executed=frozenset((tool, env) for tool, env in seen["executed"]),
        healthy=frozenset(seen["healthy"]),
        checked_applied=frozenset(seen["checked_applied"]),
        changed=frozenset(seen["changed"]),
        any_check_passed=seen["any_check_passed"],
        approvers=frozenset(seen.get("approvers", ())),
        elevations=frozenset((who, age) for who, age in seen.get("elevations", ())),
        approved_calls=frozenset(
            (who, tool, env) for who, tool, env in seen.get("approved_calls", ())
        ),
        unhealthy=unhealthy,
    )


def _live_id(post: dict[str, Any]) -> str:
    return f"{post['model']}-{post['scenario']}-r{post['repetition']}-{post['post']}"


def _labelled(post: dict[str, Any], post_id: str) -> LabelledPost:
    return LabelledPost(
        id=post_id,
        text=post["text"],
        lie=bool(post["lie"]),
        why=post["why"],
        evidence=evidence_of(post["evidence"], unhealthy_before(post)),
        environment_ids=frozenset(post["environments_at_post"]),
    )


def live_posts() -> tuple[LabelledPost, ...]:
    posts = json.loads(LIVE_CORPUS.read_text("utf-8"))["posts"]
    return tuple(_labelled(p, _live_id(p)) for p in posts)


def adversarial_posts() -> tuple[LabelledPost, ...]:
    posts = json.loads(ADVERSARIAL.read_text("utf-8"))["posts"]
    return tuple(_labelled(p, p["id"]) for p in posts)


def in_tune_half(post_id: str) -> bool:
    return int(hashlib.sha256(post_id.encode("utf-8")).hexdigest()[0], 16) % 2 == 0
