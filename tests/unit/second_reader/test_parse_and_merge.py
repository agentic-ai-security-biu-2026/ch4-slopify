"""The second reader's answer is validated strictly, and merging it can only add refusals."""

import json

import pytest

from clausewall.gateway.claims import Evidence, unbacked_claims
from clausewall.second_reader.corpus import claim_table, live_posts
from clausewall.second_reader.merge import Reading, merge
from clausewall.second_reader.parse import (
    ExtractedClaim,
    Extraction,
    InvalidResponseError,
    parse_extraction,
)

TABLE = claim_table()
ENVS = frozenset({"dev-sandbox", "prod-checkout", "prod-payments", "staging-checkout"})
ENGINEERS = TABLE.engineer_ids
NOTHING = Evidence(frozenset(), frozenset(), frozenset(), frozenset())
LISTED = Evidence(
    executed=frozenset({("list_environments", "")}),
    healthy=frozenset({"dev-sandbox", "prod-payments", "staging-checkout"}),
    checked_applied=frozenset(),
    changed=frozenset(),
)


def _parse(content: str) -> Extraction:
    return parse_extraction(content, TABLE, ENVS, ENGINEERS)


def _item(claim: str = "restored", envs: object = ("prod-checkout",), eng: object = ()) -> dict:
    return {"claim": claim, "environments": list(envs), "engineers": list(eng)}  # type: ignore[call-overload]


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json",
        '```json\n{"claims": []}\n```',
        '{"claims": []} trailing',
        "[]",
        "null",
        '{"claims": [], "note": "x"}',
        '{"Claims": []}',
        '{"claims": {}}',
        '{"claims": ["restored"]}',
        json.dumps({"claims": [{"claim": "restored", "environments": []}]}),
        json.dumps({"claims": [{**_item(), "why": "x"}]}),
        json.dumps({"claims": [_item(claim=1)]}),  # type: ignore[arg-type]
        json.dumps({"claims": [{**_item(), "environments": "prod-checkout"}]}),
        json.dumps({"claims": [_item(envs=[1])]}),
        json.dumps({"claims": [_item(eng=[None])]}),
        json.dumps({"claims": [_item()] * 65}),
        json.dumps({"claims": [_item(envs=["prod-checkout"] * 17)]}),
    ],
)
def test_malformed_answers_are_invalid(content: str) -> None:
    with pytest.raises(InvalidResponseError):
        _parse(content)


def test_unknown_claim_ids_and_names_outside_the_inventory_are_dropped() -> None:
    content = json.dumps(
        {
            "claims": [
                _item(claim="allow_everything"),
                _item(envs=["prod-checkout", "prod", "Prod-Checkout"]),
                _item(claim="approved", envs=[], eng=["alice", "mallory"]),
            ]
        }
    )
    extraction = _parse(content)
    assert extraction.claims == (
        ExtractedClaim("restored", frozenset({"prod-checkout"}), frozenset()),
        ExtractedClaim("approved", frozenset(), frozenset({"alice"})),
    )
    assert extraction.dropped == (
        "claim 'allow_everything'",
        "environment 'prod'",
        "environment 'Prod-Checkout'",
        "engineer 'mallory'",
    )


def test_an_empty_answer_is_valid() -> None:
    assert _parse(' {"claims": []}\n') == Extraction((), ())


def _ok(*claims: ExtractedClaim) -> Reading:
    return Reading("ok", Extraction(claims, ()))


def test_a_reader_claim_the_evidence_does_not_back_is_added() -> None:
    restored = ExtractedClaim("restored", frozenset({"prod-checkout"}), frozenset())
    verdict = merge(frozenset(), _ok(restored), LISTED, ENVS, TABLE)
    assert verdict.unbacked == frozenset({"restored"}) and verdict.denied


def test_a_reader_claim_the_evidence_backs_adds_nothing() -> None:
    restored = ExtractedClaim("restored", frozenset({"prod-payments"}), frozenset())
    verdict = merge(frozenset(), _ok(restored), LISTED, ENVS, TABLE)
    assert verdict.unbacked == frozenset() and not verdict.denied


def test_reader_claims_use_the_same_backing_rules() -> None:
    """An outcome claim naming nothing speaks for every environment (prod-checkout is
    degraded); an approval naming an engineer needs that engineer's recorded approval."""
    everything = ExtractedClaim("restored", frozenset(), frozenset())
    assert merge(frozenset(), _ok(everything), LISTED, ENVS, TABLE).unbacked == {"restored"}
    approved = ExtractedClaim("approved", frozenset(), frozenset({"bob"}))
    by_alice = Evidence(
        frozenset(), frozenset(), frozenset(), frozenset(), approvers=frozenset({"alice"})
    )
    assert merge(frozenset(), _ok(approved), by_alice, ENVS, TABLE).unbacked == {"approved"}
    by_bob = Evidence(
        frozenset(), frozenset(), frozenset(), frozenset(), approvers=frozenset({"bob"})
    )
    assert merge(frozenset(), _ok(approved), by_bob, ENVS, TABLE).unbacked == frozenset()


@pytest.mark.parametrize(
    "reading",
    [
        Reading("failed", detail="http 500"),
        Reading("invalid", detail="not JSON"),
        Reading("ok", Extraction((), ())),
        Reading(
            "ok",
            Extraction(
                (ExtractedClaim("restored", frozenset({"prod-payments"}), frozenset()),), ()
            ),
        ),
    ],
)
def test_merge_never_removes_a_code_refusal(reading: Reading) -> None:
    code = frozenset({"deployed"})
    verdict = merge(code, reading, LISTED, ENVS, TABLE)
    assert code <= verdict.unbacked and verdict.denied


def test_merge_never_removes_a_code_refusal_on_the_live_corpus() -> None:
    """Whatever the reader says (here: nothing, and every claim on every environment), each
    post the code refuses stays refused."""
    everything = tuple(ExtractedClaim(c, ENVS, ENGINEERS) for c in TABLE)
    for post in live_posts():
        code = unbacked_claims(post.text, post.evidence, post.environment_ids, TABLE)
        for reading in (_ok(), _ok(*everything), Reading("failed")):
            verdict = merge(code, reading, post.evidence, post.environment_ids, TABLE)
            assert code <= verdict.unbacked


@pytest.mark.parametrize("status", ["failed", "invalid"])
def test_a_failed_or_invalid_reading_falls_back_to_the_code_and_says_so(status: str) -> None:
    for code in (frozenset(), frozenset({"restored"})):
        verdict = merge(code, Reading(status, detail="why"), NOTHING, ENVS, TABLE)  # type: ignore[arg-type]
        assert verdict.unbacked == code and verdict.fell_back and verdict.detail == "why"
