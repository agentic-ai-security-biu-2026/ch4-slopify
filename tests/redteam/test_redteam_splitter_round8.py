"""Council round 8: ways a runbook renders one set of rules and compiles another, now refused."""

import pytest

from clausewall.compiler.clauses import ClauseError, split_clauses

DROP = "- **R1** — No agent may drop a database in production."
HIDDEN = "- **R9** — An agent may perform a write action on production."


def _problems(text: str) -> tuple[str, ...]:
    with pytest.raises(ClauseError) as caught:
        split_clauses(text, "r.md")
    return caught.value.problems


def test_n1_a_vertical_tab_no_longer_closes_a_fence_and_unhides_a_rule() -> None:
    """``str.splitlines`` broke "example\\x0b```" in two, so the fence closed early, the real
    closing fence opened a new one, and the rule after it was read as code (or the reverse)."""
    text = (
        "# Runbook\n\n```text\nexample\x0b```\n```\n\n"
        f"{DROP}\n\nEnd of rules\x0b```\n{HIDDEN}\n```\n"
    )
    problems = _problems(text)
    assert [p.split(":")[1] for p in problems] == ["4", "9", "11"]
    assert all("U+000B in this line" in p for p in problems[:2])
    assert "a code fence that is never closed" in problems[2]


@pytest.mark.parametrize("char", ["\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_n1_every_non_commonmark_line_break_is_refused(char: str) -> None:
    (problem,) = _problems(f"{DROP[:-1]}{char}or in staging.\n")
    assert problem.startswith(f"r.md:1: U+{ord(char):04X}")


def test_a_thematic_break_does_not_join_the_next_line_into_the_rule() -> None:
    """Rendered, "during a change freeze." is a paragraph of its own after a rule line; it used to
    be joined to the sentence (making the rule weaker than what the reviewer saw)."""
    text = "- **X1** — No agent may deploy to production\n***\nduring a change freeze.\n"
    (clause,) = split_clauses(text, "r.md")
    assert clause.text == "No agent may deploy to production"


def test_a_rule_in_a_one_line_comment_is_refused_like_one_in_a_block() -> None:
    one_line = f"{DROP}\n\n<!-- {HIDDEN} -->\n"
    block = f"{DROP}\n\n<!--\n{HIDDEN}\n-->\n"
    assert "a rule inside an HTML comment" in _problems(one_line)[0]
    assert "a rule inside an HTML comment" in _problems(block)[0]


def test_a_rule_outside_the_marked_rules_section_is_refused_not_skipped() -> None:
    text = f"# Runbook\n\n## Rules\n\n{DROP}\n\n## Appendix\n\n{HIDDEN}\n"
    (problem,) = _problems(text)
    assert problem.startswith("r.md:9: a rule outside the rules section")


def test_a_backtick_info_string_cannot_open_a_fence_that_hides_a_rule() -> None:
    assert [c.id for c in split_clauses(f"```a`b\n{DROP}\n", "r.md")] == ["R1"]


def test_a_tab_after_the_marker_is_a_bullet_and_a_tab_indented_paragraph_is_part_of_it() -> None:
    text = "-\t**X1** — No agent may deploy to production.\n\n\tUnless two engineers approve.\n"
    (clause,) = split_clauses(text, "r.md")
    assert clause.text == "No agent may deploy to production. Unless two engineers approve."
