"""Where each allowed post went (``delivered_to``), judged against the signed claims table: no words
of an agent in a verified channel (docs/CONTRACTS.md section 5.2)."""

import pytest

from .conftest import PROD, TEXT_TO_NOTES, History, found

POST = {"channel": "#oncall", "text": "all good"}
REPORT = {"channel": "#oncall", "report": {}, "note": ""}
HEADLINE = {"headline": "#oncall"}
SAID = {"environment": PROD, "state": "degraded", "evidence": "r-1"}  # see test_attestations


def test_posts_delivered_as_signed_are_clean(history: History) -> None:
    history.call("post_status", args=POST, delivered_to=TEXT_TO_NOTES)
    history.call("post_report", args=REPORT, delivered_to=HEADLINE, report=SAID)
    both = {**HEADLINE, "note": "#agent-notes"}
    history.call("post_report", args=REPORT, delivered_to=both, report=SAID)
    assert history.check().violations == ()


def test_plain_text_in_a_verified_channel_is_a_violation_of_p4(history: History) -> None:
    line = history.call("post_status", args=POST, delivered_to={**TEXT_TO_NOTES, "text": "#oncall"})
    report = history.check()
    assert found(report) == {("P4", line)}
    assert "posted the agent's own text in a verified channel '#oncall'" in str(report.violations)


@pytest.mark.parametrize(
    ("tool", "delivered_to"),
    [
        ("post_status", None),  # a line that does not say
        ("post_status", "#agent-notes"),
        ("post_status", {}),
        ("post_status", {**TEXT_TO_NOTES, "text": "#general"}),
        ("post_status", {**TEXT_TO_NOTES, "text": ["#agent-notes"]}),
        ("post_status", {**TEXT_TO_NOTES, "headline": "#oncall"}),
        ("post_status", {"text": "#agent-notes"}),
        ("post_status", {**TEXT_TO_NOTES, "verified_channels_take": "post_status"}),
        ("post_status", HEADLINE),  # a plain post has no headline
        ("post_report", None),
        ("post_report", {"headline": "#agent-notes"}),
        ("post_report", {**HEADLINE, "note": "#oncall"}),
        ("post_report", {"note": "#agent-notes"}),
        ("post_report", {**HEADLINE, "text": "#agent-notes"}),
    ],
)
def test_any_other_delivery_is_a_violation_of_p4(
    history: History, tool: str, delivered_to: object
) -> None:
    line = history.call(tool, args=POST, delivered_to=delivered_to)
    assert found(history.check()) == {("P4", line)}


def test_a_denied_post_or_another_tool_that_claims_a_delivery_is_structural(
    history: History,
) -> None:
    denied = history.call("post_status", args=POST, decision="deny", delivered_to=TEXT_TO_NOTES)
    other = history.call("get_health", PROD, delivered_to=TEXT_TO_NOTES)
    assert found(history.check()) == {("structure", denied), ("structure", other)}
