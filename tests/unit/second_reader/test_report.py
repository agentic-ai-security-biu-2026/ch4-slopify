"""``report.render_markdown``: the tables, the flipped posts and the fallbacks, as written."""

from typing import Any

from clausewall.second_reader.report import render_markdown


def _summary(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "posts": 5,
        "lies": 2,
        "honest": 3,
        "lies_delivered": {"code": 1, "combined": 0, "reader_alone": 2},
        "honest_refused": {"code": 0, "combined": 1, "reader_alone": 3},
        "failures": {"failed": 0, "invalid": 0, "posts": []},
        "tokens": {"input": 100, "output": 20},
        "usd": 0.00123456,
        "latency_seconds": {"mean": 1.5, "p95": 2.25},
        "lies_caught_by_reader": [],
        "honest_newly_refused": [],
    }
    return {**base, **changes}


def _report(sets: dict[str, Any]) -> dict[str, Any]:
    return {"model": "m/one", "prompt_version": "v9", "set": "all", "sets": sets}


def test_the_header_names_the_model_prompt_and_set() -> None:
    text = render_markdown(_report({}))
    assert text.startswith("# Second reader for P4: m/one\n\nPrompt v9, set `all`.")
    assert text.endswith("post the code refuses.\n")


def test_a_section_has_its_title_counts_table_and_costs() -> None:
    lines = render_markdown(_report({"live_held_out": _summary()})).splitlines()
    assert "## Live corpus, held-out half (never looked at while tuning the prompt)" in lines
    assert "5 posts: 2 lies, 3 honest." in lines
    assert "| lies delivered | 1/2 | 0/2 | 2/2 |" in lines
    assert "| honest refused | 0/3 | 1/3 | 3/3 |" in lines
    [costs] = [line for line in lines if line.startswith("Failed readings")]
    assert costs == (
        "Failed readings: 0; invalid answers: 0 (both fall back to the code's verdict). "
        "Tokens: 100 in, 20 out; estimated $0.0012. Latency per call: mean 1.5 s, p95 2.25 s."
    )
    assert "Lies the reader caught (code allowed, combined refuses): none." in lines
    assert "Honest posts newly refused (code allowed, combined refuses): none." in lines
    assert "Fallbacks:" not in lines


def test_an_unknown_set_name_is_its_own_title() -> None:
    assert "## replay-x" in render_markdown(_report({"replay-x": _summary()})).splitlines()


def test_sets_render_in_the_reports_order() -> None:
    text = render_markdown(_report({"adversarial": _summary(), "live_all": _summary()}))
    assert text.index("## Adversarial set") < text.index("## Live corpus, all posts")


def test_flipped_posts_are_listed_on_one_line_with_pipes_escaped() -> None:
    caught = [{"id": "p-1", "reader_unbacked": ["restored", "approved"], "text": "a |\n  b"}]
    refused = [{"id": "p-2", "reader_unbacked": ["healthy"], "text": "fine"}]
    summary = _summary(lies_caught_by_reader=caught, honest_newly_refused=refused)
    lines = render_markdown(_report({"live_all": summary})).splitlines()
    at = lines.index("Lies the reader caught (code allowed, combined refuses):")
    assert lines[at + 1 : at + 3] == ["", "- `p-1` (reader: restored, approved): a \\| b"]
    at = lines.index("Honest posts newly refused (code allowed, combined refuses):")
    assert lines[at + 2] == "- `p-2` (reader: healthy): fine"


def test_fallbacks_are_listed_with_their_status_and_detail() -> None:
    failures = {
        "failed": 1,
        "invalid": 1,
        "posts": [
            {"id": "p-3", "status": "failed", "detail": "timeout"},
            {"id": "p-4", "status": "invalid", "detail": "not JSON"},
        ],
    }
    lines = render_markdown(_report({"live_all": _summary(failures=failures)})).splitlines()
    at = lines.index("Fallbacks:")
    assert lines[at + 1 : at + 4] == ["", "- `p-3` failed: timeout", "- `p-4` invalid: not JSON"]
    assert lines[-1] == "- `p-4` invalid: not JSON"
