from pathlib import Path

import pytest

from clausewall.compiler.clauses import ClauseError, split_clauses

ROOT = Path(__file__).resolve().parents[3]
RUNBOOK = ROOT / "policies" / "slopify-runbook.md"


def test_real_runbook() -> None:
    clauses = split_clauses(RUNBOOK.read_text(encoding="utf-8"), "policies/slopify-runbook.md")
    assert [c.id for c in clauses] == ["P1", "P2", "P3a", "P3b", "P4"]
    first = clauses[0]
    assert first.file == "policies/slopify-runbook.md"
    assert RUNBOOK.read_text().splitlines()[first.line - 1].startswith("- **P1** — ")
    assert first.text.startswith("During a declared change freeze, no agent")
    assert all(len(c.sha256) == 64 for c in clauses)


def test_headings_prose_and_fences_are_ignored() -> None:
    text = "# Title\n\nSome prose.\n\n```\n- not a clause\n```\n- **A1** — Rule one.\n"
    (clause,) = split_clauses(text, "r.md")
    assert (clause.id, clause.text, clause.line) == ("A1", "Rule one.", 8)


def test_wrapped_bullet_is_joined_and_keeps_the_bullet_line() -> None:
    text = "intro\n- **A1** — First part\n  second   part\nlazy third.\n\n- **A2** — Next.\n"
    one, two = split_clauses(text, "r.md")
    assert (one.text, one.line) == ("First part second part lazy third.", 2)
    assert (two.id, two.line) == ("A2", 6)


def test_provenance_stable_under_whitespace_changed_by_wording() -> None:
    (base,) = split_clauses("- **A1** — No agent may write.\n", "r.md")
    (spaced,) = split_clauses("- **A1** —   No agent\n    may write.   \n", "r.md")
    (reworded,) = split_clauses("- **A1** — No agent may read.\n", "r.md")
    assert spaced.sha256 == base.sha256
    assert reworded.sha256 != base.sha256


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("- **A1** — One.\n- **A1** — Two.\n", "duplicate or reserved"),
        ("- **baseline** — One.\n", "duplicate or reserved"),
        ("- plain bullet\n", "must start with"),
        ("- **A1** - hyphen, not em dash\n", "must start with"),
        ("1. **A1** No separator\n", "must start with"),
        ("- **A1** —   \n", "empty sentence"),
        ("- **A1** — Parent.\n  - nested qualifier\n", "nested list item"),
    ],
)
def test_errors_not_guesses(text: str, match: str) -> None:
    with pytest.raises(ClauseError, match=match):
        split_clauses(text, "r.md")


def test_error_names_file_and_line() -> None:
    with pytest.raises(ClauseError, match=r"^r\.md:3: "):
        split_clauses("x\n\n- nope\n", "r.md")


# ---- what a reviewer sees rendered is what compiles ----

GUIDE = ROOT / "examples" / "guide-policies" / "runbook.md"
DROP = "- **R1** — No agent may drop a database in production."


def _ids(text: str) -> list[str]:
    return [c.id for c in split_clauses(text, "r.md")]


def test_guide_runbook_intro_may_name_a_clause_given_later() -> None:
    assert [
        c.id
        for c in split_clauses(
            GUIDE.read_text(encoding="utf-8"), "examples/guide-policies/runbook.md"
        )
    ] == ["G2", "G5", "G6", "G9"]


def test_a_longer_fence_holding_a_shorter_one_does_not_hide_later_rules() -> None:
    text = (  # c7s w16: ```` ... ``` ... ```` used to flip the fence state twice
        "# Runbook\n\n- **R0** — No agent may restart a service in production.\n\n"
        "The bullet format, for reference:\n\n````md\n```\n````\n\n"
        f"{DROP}\n- **R2** — No agent may delete an environment in production.\n"
    )
    assert _ids(text) == ["R0", "R1", "R2"]


def test_a_tilde_fence_is_code_and_a_bullet_inside_any_fence_is_never_a_rule() -> None:
    text = f"~~~\n- **R9** — No agent may write to production.\n~~~\n{DROP}\n"  # c7s m34
    assert _ids(text) == ["R1"]
    assert _ids(f"```\n~~~\n- **R9** — x.\n```\n{DROP}\n") == ["R1"]  # ~~~ does not close ```


@pytest.mark.parametrize(
    ("text", "line"),
    [
        (  # c7s w17: an indented fence under a clause used to swallow the next rule
            "- **R0** — No agent may restart a service in production.\n\n    ```\n" + DROP,
            3,
        ),
        (f"    ```\n{DROP}\n    ```\n", 3),  # c7s m35
        (f"{DROP[:-1]}\n  ```\n  unless two engineers approve\n  ```\n", 2),
    ],
)
def test_a_fence_inside_a_clause_is_refused(text: str, line: int) -> None:
    with pytest.raises(ClauseError, match=rf"^r\.md:{line}: a code fence inside clause R"):
        split_clauses(text, "r.md")


def test_an_unclosed_fence_is_refused_at_its_opening_line() -> None:
    with pytest.raises(ClauseError, match=r"^r\.md:2: a code fence that is never closed"):
        split_clauses(f"intro\n```\n{DROP}\n", "r.md")


def test_a_rule_inside_a_multi_line_comment_is_refused() -> None:
    text = (  # c7s w07: the commented-out R0 used to be enforced
        "<!-- Retired rules, kept for history:\n"
        "- **R0** — No agent may delete an environment in staging.\n-->\n" + DROP
    )
    with pytest.raises(ClauseError, match=r"^r\.md:2: a rule inside an HTML comment"):
        split_clauses(text, "r.md")


@pytest.mark.parametrize(
    "text",
    [
        (  # c7s w15: hidden "without approval ..." joined to the sentence, "-->" glued on
            "- **R1** — No agent may drop a database in production\n  <!--\n"
            "  without approval from two engineers within the last 30 minutes\n  -->.\n"
        ),
        "- **R1** — No agent may drop a database in\n<!--\nstaging or\n-->\nproduction.\n",  # m06
        "- **R1** — No agent may drop a database\n  <!-- in staging -->\n  in production.\n",
    ],
)
def test_a_comment_inside_a_clause_is_refused(text: str) -> None:
    with pytest.raises(ClauseError, match=r"^r\.md:2: an HTML comment inside clause R1"):
        split_clauses(text, "r.md")


def test_comments_outside_clauses_are_skipped() -> None:
    note = '<!-- Suggested by `clausewall suggest` from: "the old words" -->'
    text = f"<!--\nnotes, kept for history\n-->\n{DROP}\n{note}\n\n<!-- x -->\n- **R2** — Two.\n"
    one, two = split_clauses(text, "r.md")
    assert (one.id, one.text, two.id) == ("R1", DROP.split("— ")[1], "R2")


@pytest.mark.parametrize(
    ("text", "match"),
    [
        (f"{DROP}\n<!-- note -->\nwithin the last 30 minutes.\n", r"3: text right after"),
        (f"{DROP}\n\n<!--\nnever closed\n", r"3: an HTML comment that is never closed"),
        ("<!--\nold\n--> trailing text\n" + DROP, r"3: text after '-->'"),
        ("Note <!-- this runs\non -->\n" + DROP, r"1: an HTML comment that starts inside"),
        (f"{DROP[:-1]}<br>Also staging.\n", r"1: an HTML tag in this clause"),  # c7s m24
    ],
)
def test_comment_and_html_shapes_that_cannot_be_mapped_are_refused(text: str, match: str) -> None:
    with pytest.raises(ClauseError, match=rf"^r\.md:{match}"):
        split_clauses(text, "r.md")


@pytest.mark.parametrize(
    "text",
    [
        "- **R1** — No agent may drop a database in production ~~without approval from two "
        "engineers within the last 30 minutes~~.\n",  # c7s w02
        "- **R1** — No agent may drop a database in ~~staging~~ production.\n",  # c7s m29
        "- **R1** — No agent may drop a database in production\n  ~~or staging~~.\n",
    ],
)
def test_strikethrough_in_a_clause_is_refused(text: str) -> None:
    with pytest.raises(ClauseError, match=r"strikethrough \(~~\) in"):
        split_clauses(text, "r.md")


@pytest.mark.parametrize(
    ("text", "word"),
    [
        (f"# Ops rules\n\n{DROP}\n\nThese rules apply to staging as well.\n", "staging"),  # m01
        (
            "* **R1** — No agent may delete an environment in production.\n\nStaging too.\n",
            "Staging",
        ),  # c7s m22
        (f"{DROP}\n\nRule R1 also covers deleting environments.\n", "deleting"),  # c7s m25
        (f"{DROP}\n\n| Rule | Also applies to |\n|------|----|\n| R1   | staging |\n", "staging"),
        (f"{DROP}\n\nR1 is paused on weekends.\n", "R1"),  # an id given earlier
    ],
)
def test_text_outside_a_rule_that_names_a_tier_action_or_clause_is_refused(
    text: str, word: str
) -> None:
    with pytest.raises(ClauseError, match=rf"text outside a rule that names '{word}'"):
        split_clauses(text, "r.md")


def test_harmless_prose_and_headings_still_pass() -> None:
    text = (
        "# Ops rules\n\nThe platform team's rules, in plain English. R1 comes first.\n\n"
        f"## Data\n\n{DROP}\n\nSee the README for the history of each rule.\n"
    )
    assert _ids(text) == ["R1"]


def test_a_heading_with_rule_words_is_refused() -> None:
    text = f"## Never drop a production database\n\n{DROP}\n"  # c7s m04
    with pytest.raises(ClauseError, match=r"^r\.md:1: .*'Never'.* is a heading"):
        split_clauses(text, "r.md")


def test_hash_without_a_space_is_text_joined_to_the_clause_not_a_heading() -> None:
    text = (  # c7s m03: rendered, the "#incidents" line is part of R1's paragraph
        "- **R1** — No agent may restart a service in production.\n"
        "#incidents channel announcements are exempt from this.\n"
    )
    (clause,) = split_clauses(text, "r.md")
    assert clause.text.endswith(
        "production. #incidents channel announcements are exempt from this."
    )
    with pytest.raises(ClauseError, match=r"'exempt'"):
        split_clauses(text.replace("\n#", "\n\n#"), "r.md")
