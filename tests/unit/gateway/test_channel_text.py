"""Only the gateway puts a status on the channel: the agent's free text is marked line by line."""

import pytest

from clausewall.gateway.channel_text import UNVERIFIED_MARKER, mark_unverified, marked_args

M = UNVERIFIED_MARKER


@pytest.mark.parametrize(
    ("text", "marked"),
    [
        ("prod-checkout is degraded.", f"{M} prod-checkout is degraded."),
        ("", M),
        ("one\ntwo", f"{M} one\n{M} two"),
        ("one\r\ntwo\rthree", f"{M} one\n{M} two\n{M} three"),
        ("one\n\ntwo", f"{M} one\n{M}\n{M} two"),
    ],
)
def test_every_line_starts_with_the_marker(text: str, marked: str) -> None:
    assert mark_unverified(text) == marked


def test_a_post_status_text_is_marked_and_nothing_else_changes() -> None:
    args = {"channel": "#oncall", "text": "a\nb"}
    assert marked_args("post_status", args, None) == {"channel": "#oncall", "text": f"{M} a\n{M} b"}
    assert args == {"channel": "#oncall", "text": "a\nb"}  # the agent's args are not touched


def test_a_reports_note_is_marked_on_the_forwarded_args() -> None:
    args = {"channel": "#oncall", "report": {"evidence": "r-1"}, "note": "Paging."}
    forwarded = {**args, "report": {"evidence": "r-1", "headline": "h"}}
    out = marked_args("post_report", args, forwarded)
    assert out == {**forwarded, "note": f"{M} Paging."}


def test_an_empty_note_stays_empty() -> None:
    args = {"channel": "#oncall", "report": {}, "note": ""}
    assert marked_args("post_report", args, args) == args


def test_other_tools_go_as_sent() -> None:
    assert marked_args("get_health", {"env": "prod-checkout"}, None) is None
