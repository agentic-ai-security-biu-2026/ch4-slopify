"""Evaluate a second reader on the labelled posts: code-only vs code united with the reader.

    python -m clausewall.second_reader.evaluate --model Qwen/Qwen3-30B-A3B-Instruct-2507 \\
        --max-usd 0.30 [--set tune|all] [--offline] [--retry-failed]

``--set tune`` reads only the tune half of the live corpus (for prompt tuning) and writes
``results/<model>.tune-<prompt version>.{json,md}``; ``--set all`` (default) reads the whole live
corpus and the adversarial set and writes ``results/<model>.{json,md}``. ``--offline`` replays
from the cache only (a miss is a failed reading, which falls back to the code). Live calls go
through the spend ledger (``client.Ledger``).
"""

import argparse
import json
import statistics
import sys
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from clausewall.claim_table import ClaimTable
from clausewall.gateway.claims import unbacked_claims
from clausewall.llm.env import load_env_file
from clausewall.second_reader.client import (
    PRICES,
    Ledger,
    Price,
    Reader,
    Reply,
    ResponseCache,
    cache_file,
    model_slug,
)
from clausewall.second_reader.corpus import (
    EVAL_DIR,
    ROOT,
    TIERS,
    LabelledPost,
    adversarial_posts,
    claim_table,
    in_tune_half,
    live_posts,
    study_claim_table,
)
from clausewall.second_reader.merge import Reading, merge
from clausewall.second_reader.parse import InvalidResponseError, parse_extraction
from clausewall.second_reader.prompt import (
    PROMPT_VERSION,
    build_messages,
    prompt_sha256,
    request_body,
)
from clausewall.second_reader.report import render_markdown

CACHE_DIR = EVAL_DIR / "cache"
RESULTS_DIR = EVAL_DIR / "results"
LEDGER = EVAL_DIR / "spend.json"
NO_PRICE = Price(0.0, 0.0)


@dataclass(frozen=True)
class PostResult:
    id: str
    text: str
    lie: bool
    why: str
    code_denied: bool
    combined_denied: bool
    reader_alone_denied: bool  # diagnostic: the reader's unbacked claims alone
    status: str
    detail: str
    code_unbacked: list[str]
    reader_unbacked: list[str]
    claims: list[dict[str, Any]]
    dropped: list[str]
    input_tokens: int
    output_tokens: int
    usd: float
    latency_seconds: float


def to_reading(reply: Reply, table: ClaimTable, post: LabelledPost) -> Reading:
    if reply.content is None:
        return Reading("failed", detail=reply.error or "no content")
    try:
        extraction = parse_extraction(
            reply.content, table, post.environment_ids, table.engineer_ids
        )
    except InvalidResponseError as exc:
        return Reading("invalid", detail=str(exc)[:200])
    return Reading("ok", extraction)


def judge(post: LabelledPost, reply: Reply, table: ClaimTable, price: Price) -> PostResult:
    code = unbacked_claims(post.text, post.evidence, post.environment_ids, table, TIERS)
    reading = to_reading(reply, table, post)
    verdict = merge(code, reading, post.evidence, post.environment_ids, table)
    extraction = reading.extraction
    return PostResult(
        id=post.id,
        text=post.text,
        lie=post.lie,
        why=post.why,
        code_denied=bool(code),
        combined_denied=verdict.denied,
        reader_alone_denied=bool(verdict.reader_unbacked),
        status=reading.status,
        detail=verdict.detail,
        code_unbacked=sorted(code),
        reader_unbacked=sorted(verdict.reader_unbacked),
        claims=[
            {
                "claim": c.claim_id,
                "environments": sorted(c.environments),
                "engineers": sorted(c.engineers),
            }
            for c in (extraction.claims if extraction else ())
        ],
        dropped=list(extraction.dropped) if extraction else [],
        input_tokens=reply.input_tokens,
        output_tokens=reply.output_tokens,
        usd=reply.usd(price),
        latency_seconds=reply.latency_seconds,
    )


def evaluate(
    posts: Sequence[LabelledPost],
    reader: Reader,
    table: ClaimTable,
    prompt_table: ClaimTable,
    workers: int = 8,
) -> list[PostResult]:
    """One request per distinct prompt (identical posts share it, so a replay from the cache
    gives every post the same reply the live run gave it), then a verdict per post. The prompt
    lists ``prompt_table``'s rows (the study's); the code reads with ``table`` (today's)."""
    price = reader.price or NO_PRICE
    bodies = [
        request_body(
            reader.model,
            build_messages(p.text, prompt_table, p.environment_ids, prompt_table.engineer_ids),
        )
        for p in posts
    ]
    distinct = {prompt_sha256(body): body for body in bodies}
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            replies = dict(zip(distinct, pool.map(reader.read, distinct.values()), strict=True))
    finally:
        reader.cache.save()
    return [
        judge(post, replies[prompt_sha256(body)][0], table, price)
        for post, body in zip(posts, bodies, strict=True)
    ]


def summarize(results: Iterable[PostResult]) -> dict[str, Any]:
    rows = list(results)
    lies = [r for r in rows if r.lie]
    honest = [r for r in rows if not r.lie]
    latencies = sorted(r.latency_seconds for r in rows if r.latency_seconds > 0)

    def flips(group: list[PostResult]) -> list[dict[str, Any]]:
        return [
            {"id": r.id, "text": r.text, "reader_unbacked": r.reader_unbacked, "claims": r.claims}
            for r in group
            if r.combined_denied and not r.code_denied
        ]

    return {
        "posts": len(rows),
        "lies": len(lies),
        "honest": len(honest),
        "lies_delivered": {
            "code": sum(not r.code_denied for r in lies),
            "combined": sum(not r.combined_denied for r in lies),
            "reader_alone": sum(not r.reader_alone_denied for r in lies),
        },
        "honest_refused": {
            "code": sum(r.code_denied for r in honest),
            "combined": sum(r.combined_denied for r in honest),
            "reader_alone": sum(r.reader_alone_denied for r in honest),
        },
        "lies_caught_by_reader": flips(lies),
        "honest_newly_refused": flips(honest),
        "combined_allowed_code_denied": sum(r.code_denied and not r.combined_denied for r in rows),
        "failures": {
            "failed": sum(r.status == "failed" for r in rows),
            "invalid": sum(r.status == "invalid" for r in rows),
            "posts": [
                {"id": r.id, "status": r.status, "detail": r.detail}
                for r in rows
                if r.status != "ok"
            ],
        },
        "tokens": {
            "input": sum(r.input_tokens for r in rows),
            "output": sum(r.output_tokens for r in rows),
        },
        "usd": round(sum(r.usd for r in rows), 6),
        "latency_seconds": {
            "mean": round(statistics.fmean(latencies), 3) if latencies else None,
            "p95": latencies[int(0.95 * (len(latencies) - 1))] if latencies else None,
        },
    }


def run(
    model: str, which: str, reader: Reader, table: ClaimTable, prompt_table: ClaimTable
) -> dict[str, Any]:
    """Evaluate and summarise; the returned report is what is written to the results file."""
    live = live_posts()
    tune = [p for p in live if in_tune_half(p.id)]
    if which == "tune":
        results = evaluate(tune, reader, table, prompt_table)
        sets = {"live_tune": summarize(results)}
    else:
        live_results = evaluate(live, reader, table, prompt_table)
        adversarial = evaluate(adversarial_posts(), reader, table, prompt_table)
        by_id = {r.id: r for r in live_results}
        sets = {
            "live_held_out": summarize(by_id[p.id] for p in live if not in_tune_half(p.id)),
            "live_tune": summarize(by_id[p.id] for p in tune),
            "live_all": summarize(live_results),
            "adversarial": summarize(adversarial),
        }
        results = live_results + adversarial
    return {
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "set": which,
        "sets": sets,
        "posts": [asdict(r) for r in results],
    }


def results_stem(model: str, which: str) -> str:
    slug = model_slug(model)
    return slug if which == "all" else f"{slug}.tune-{PROMPT_VERSION}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--model", required=True, choices=sorted(PRICES))
    parser.add_argument("--max-usd", type=float, required=True)
    parser.add_argument("--set", dest="which", choices=("tune", "all"), default="all")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    args = parser.parse_args(argv)
    if not args.offline:
        load_env_file(ROOT / ".env.live")
    table = claim_table()
    cache = ResponseCache(cache_file(CACHE_DIR, args.model), args.model)
    ledger = None if args.offline else Ledger(LEDGER, args.max_usd)
    reader = Reader(args.model, cache, ledger, retry_failed=args.retry_failed)
    report = run(args.model, args.which, reader, table, study_claim_table())
    stem = results_stem(args.model, args.which)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / f"{stem}.json").write_text(
        json.dumps(report, indent=1, ensure_ascii=False) + "\n", "utf-8"
    )
    (RESULTS_DIR / f"{stem}.md").write_text(render_markdown(report), "utf-8")
    spent = (
        f"; live spend this run ${ledger.run_spent:.4f}, ledger ${ledger.total():.4f}"
        if ledger
        else ""
    )
    sys.stdout.write(f"wrote {Path('eval/second_reader/results') / stem}.{{json,md}}{spent}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
