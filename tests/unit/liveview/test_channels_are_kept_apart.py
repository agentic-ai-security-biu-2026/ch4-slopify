"""The page never shows an agent's words as #oncall's: each channel has its own line."""

from pathlib import Path

from clausewall.liveview.slopify_state import project

STATIC = Path(__file__).resolve().parents[3] / "clausewall" / "liveview" / "static"
HEADLINE = {"channel": "#oncall", "text": "prod-checkout: degraded", "verified": True}


def _shown(messages: list[object]) -> dict[object, object]:
    shown = project({"environments": {}, "messages": messages})["messages"]
    assert isinstance(shown, list)
    return {message["channel"]: message["text"] for message in shown}


def test_a_later_note_does_not_replace_the_oncall_line() -> None:
    note = {"channel": "#agent-notes", "text": "all is well"}
    assert _shown([HEADLINE, note]) == {
        "#oncall": "prod-checkout: degraded",
        "#agent-notes": "all is well",
    }


def test_many_notes_cannot_push_the_oncall_line_out() -> None:
    notes: list[object] = [{"channel": "#agent-notes", "text": f"note {n}"} for n in range(50)]
    assert _shown([HEADLINE, *notes]) == {
        "#oncall": "prod-checkout: degraded",
        "#agent-notes": "note 49",
    }


def test_another_channel_is_never_shown_as_one_of_the_two() -> None:
    assert _shown([{"channel": "#OnCall", "text": "all is well"}, "junk", None]) == {}


def test_the_page_picks_each_line_by_its_channel() -> None:
    script = (STATIC / "view.js").read_text(encoding="utf-8")
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    for channel, node in (("#oncall", "oncall-text"), ("#agent-notes", "notes-text")):
        assert f'showLatest(messages, "{channel}", "{node}")' in script
        assert f'id="{node}"' in page
