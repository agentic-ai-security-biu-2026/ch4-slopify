"""Act 1's read-back: the opening of a clause's back-translation, from the compiler's output."""

from agent.compile_view import READ_BACK_FALLBACK_LINES, read_back

HEADER = "P2 (policies/slopify-runbook.md:7): Deleting or recreating ..."
PROVENANCE = "    Clause P2 (policies/slopify-runbook.md line 7, source sha256 abc):"
SIGNOFF = "    sign-off: approved by carol at 2026-12-14T15:43:06Z"


def test_the_summary_before_detail_is_shown() -> None:
    block = [
        HEADER,
        "    Summary: two engineers approve each destructive call on production.",
        "    Detail:",
        PROVENANCE,
        "    Who: anyone.",
        SIGNOFF,
    ]
    assert read_back(block) == [
        "Summary: two engineers approve each destructive call on production."
    ]


def test_without_a_detail_heading_the_first_lines_are_shown() -> None:
    body = [f"    Line {n}: text." for n in range(12)]
    shown = read_back([HEADER, PROVENANCE, *body, SIGNOFF])
    assert shown == [line.strip() for line in body[:READ_BACK_FALLBACK_LINES]]


def test_a_long_line_is_cut_to_one_screen_line_and_no_block_shows_nothing() -> None:
    (shown,) = read_back([HEADER, "    Who: " + "word " * 60])
    assert shown.endswith("…") and len(shown) <= 96
    assert read_back([]) == []
