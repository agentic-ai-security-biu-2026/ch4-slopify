"""Only the gateway writes in a verified channel: an agent's words go to the notes channel, marked
line by line, and the signed claims table names both."""

from pathlib import Path

import pytest

from clausewall.catalog import load_catalog
from clausewall.claim_report_text import channel_lines
from clausewall.claim_table import CLAIMS_FILE, ClaimTableError, load_claim_table
from clausewall.claim_types import ChannelRoutes
from clausewall.gateway.channel_text import (
    UNVERIFIED_MARKER,
    deliver_report,
    deliver_text,
    delivery_notice,
    mark_unverified,
)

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


ROUTES = ChannelRoutes(("#oncall",), "#agent-notes")


def test_a_text_goes_to_the_notes_channel_marked() -> None:
    sent = deliver_text("a\nb", ROUTES, "post_report")
    assert sent.args == {"channel": "#agent-notes", "text": f"{M} a\n{M} b"}
    assert sent.delivered_to == {"text": "#agent-notes", "verified_channels_take": "post_report"}


def test_a_note_is_marked_and_routed_apart_from_the_headline() -> None:
    sent = deliver_report("#oncall", {"headline": "h"}, "Paging.", ROUTES)
    assert sent.args == {
        "channel": "#oncall",
        "report": {"headline": "h", "notes_channel": "#agent-notes"},
        "note": f"{M} Paging.",
    }
    assert sent.delivered_to == {"headline": "#oncall", "note": "#agent-notes"}
    notice = delivery_notice(sent.delivered_to, ROUTES)
    assert notice is not None and notice.startswith("Your note was posted in #agent-notes")


def test_a_report_without_a_note_posts_only_its_headline() -> None:
    sent = deliver_report("#oncall", {"headline": "h"}, "", ROUTES)
    assert sent.args == {"channel": "#oncall", "report": {"headline": "h"}, "note": ""}
    assert sent.delivered_to == {"headline": "#oncall"}
    assert delivery_notice(sent.delivered_to, ROUTES) is None


# ---- the signed table's channels ----

ROOT = Path(__file__).resolve().parents[3]
CATALOG = load_catalog(ROOT / "policies" / "tools.yaml")
SOURCE = (ROOT / "policies" / CLAIMS_FILE).read_text("utf-8")


def test_the_shipped_table_verifies_oncall_and_sends_words_to_agent_notes() -> None:
    table = load_claim_table(SOURCE.encode(), CATALOG)
    assert table.channels == ROUTES
    text = "\n".join(channel_lines(table.channels, table.report))
    assert "Nothing an agent writes is posted there, true or false." in text
    assert (
        "a lie in words the table above does not list can still be posted in #agent-notes" in text
    )


def test_p4_cannot_be_put_in_words_to_sign_without_its_channels() -> None:
    table = load_claim_table(SOURCE.encode(), CATALOG)
    with pytest.raises(ValueError, match="must say where posts go"):
        channel_lines(None, table.report)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('verified: ["#oncall"]', "verified: []"),
        ('verified: ["#oncall"]', 'verified: ["#oncall", "#agent-notes"]'),
        ('verified: ["#oncall"]', 'verified: ["oncall"]'),
        ('verified: ["#oncall"]', 'verified: ["#OnCall"]'),
        ('notes: "#agent-notes"', 'notes: "#oncall"'),
        ('notes: "#agent-notes"', 'notes: ""'),
    ],
)
def test_channels_that_cannot_keep_words_apart_are_refused(old: str, new: str) -> None:
    assert SOURCE.count(old) == 1
    with pytest.raises(ClaimTableError):
        load_claim_table(SOURCE.replace(old, new).encode(), CATALOG)


def test_channels_without_a_report_tool_are_refused() -> None:
    head, rest = SOURCE.split("\nreport:\n")
    with pytest.raises(ClaimTableError, match="report"):
        load_claim_table(
            (head + "\nchannels:\n" + rest.split("\nchannels:\n")[1]).encode(), CATALOG
        )


def test_a_catalog_with_another_tool_that_names_a_channel_is_refused() -> None:
    other = CATALOG.tools["post_status"].model_copy()
    catalog = CATALOG.model_copy(update={"tools": {**CATALOG.tools, "shout": other}})
    with pytest.raises(ClaimTableError, match="'shout' can write to a channel"):
        load_claim_table(SOURCE.encode(), catalog)
