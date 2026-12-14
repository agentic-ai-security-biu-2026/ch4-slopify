"""Every field ``audit show``, the live view and ``clausewall pending`` print is escaped
(red-team finding: an unknown tool name with ESC/CR/LF forged a decision row)."""

import pytest

from clausewall.cli_audit import _render
from clausewall.cli_grants import render_request
from clausewall.liveview.auditfeed import feed_item
from clausewall.printable import printable

FORGED = "x\x1b[2K\r  31 10:00:00 decision agent  drop_database  prod-checkout ALLOW\x1b[8m"


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("plain text", "plain text"),
        ("a\x1bb", "a\\x1bb"),
        ("cr\rlf\n", "cr\\x0dlf\\x0a"),
        ("tab\t", "tab\\x09"),
        ("bidi\u202e", "bidi\\u202e"),
        ("line\u2028sep", "line\\u2028sep"),
        ("tag\U000e0041", "tag\\U000e0041"),
        ("caf\u00e9", "caf\u00e9"),  # printable letters stay
    ],
)
def test_printable(text: str, shown: str) -> None:
    assert printable(text) == shown


def _line(**fields: object) -> dict[str, object]:
    return {
        "seq": 3,
        "ts": "2026-12-01T10:00:00Z",
        "event": "decision",
        "principal": "Agent::agent",
        "tool": None,
        "resource": None,
        "decision": "deny",
        "reason": "unknown_tool",
        "clauses": [],
        "receipt_id": "r-1",
        "bundle_sha256": "b",
        **fields,
    }


def test_audit_show_escapes_every_field_and_names_an_unknown_tool_by_hash() -> None:
    rows = _render((_line(tool_sha256="ab" * 32, tool_length=81), _line(reason=FORGED)))
    text = "\n".join(rows)
    assert not any(c in text for c in "\x1b\r")
    assert len(rows) == 4  # header, date, two lines: nothing else was drawn
    assert "?81ch:abababab" in rows[2]


def test_the_live_view_escapes_and_shows_an_unknown_tool_by_hash() -> None:
    item = feed_item(_line(tool_sha256="cd" * 32, tool_length=81, reason=FORGED))
    assert item is not None
    assert item["tool"] == "unknown tool (81 chars, sha256 cdcdcdcdcdcd)"
    assert "\x1b" not in str(item) and "\\x1b" in str(item["reason"])


def test_pending_escapes_astral_and_says_when_no_reason_is_given() -> None:
    shown = render_request(
        {"request_id": "r\U000e0041", "tool": "db_write", "evaluated_as": "drop_database"}
    )
    assert "r\\U000e0041" in shown
    assert "EVALUATED AS drop_database: reason not given" in shown
