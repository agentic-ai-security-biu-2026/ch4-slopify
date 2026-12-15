"""The rules section, all problems in one error, and the CommonMark block rules.

``runbooks_realistic/`` holds five realistic runbooks (kept unchanged): none compiles as
written, because documentation outside the rules is read as strictly as the rules; each compiles
once its rules are marked as the rules section.
"""

from pathlib import Path

import pytest

from clausewall.compiler.clauses import ClauseError, split_clauses

ROOT = Path(__file__).resolve().parents[3]
RUNBOOKS = Path(__file__).resolve().parent / "runbooks_realistic"
DROP = "- **R1** — No agent may drop a database in production."


def _ids(text: str) -> list[str]:
    return [c.id for c in split_clauses(text, "r.md")]


def _problems(text: str) -> tuple[str, ...]:
    with pytest.raises(ClauseError) as caught:
        split_clauses(text, "r.md")
    return caught.value.problems


def _realistic(name: str) -> str:
    return (RUNBOOKS / name).read_text(encoding="utf-8")


# ---- realistic runbooks: documentation is documentation once the rules are marked ----

MARKED = {  # how each runbook marks its rules section, and the clauses it then compiles
    "r1.md": (("## Rules for agents\n", "## Rules\n"), ["R1", "R2"]),
    "r2.md": (("## Policy\n", "## Clausewall rules\n"), ["PAY-1", "PAY-2"]),
    "r3.md": (("## Rules\n", "## Rules\n"), ["DB1", "DB2"]),  # already marked
    "r4.md": (
        ("\n## Rollback", "<!-- clausewall:end -->\n\n## Rollback"),
        ["REL-1", "REL-2"],
    ),
    "r5.md": (
        ("\n## During an incident", "<!-- clausewall:end -->\n\n## During an incident"),
        ["IR1", "IR2"],
    ),
}


@pytest.mark.parametrize("name", sorted(MARKED))
def test_a_realistic_runbook_compiles_once_its_rules_are_marked(name: str) -> None:
    (old, new), ids = MARKED[name]
    text = _realistic(name).replace(old, new, 1)
    start = {"r4.md": "## Guardrails\n\n", "r5.md": "## Agent rules\n\n"}.get(name)
    if start is not None:
        text = text.replace(start, f"{start}<!-- clausewall:rules -->\n", 1)
    assert _ids(text) == ids


@pytest.mark.parametrize(
    ("name", "lines"),
    [("r1.md", [10, 12]), ("r2.md", [12, 13, 14, 18]), ("r4.md", [17, 18]), ("r5.md", [11])],
)
def test_unmarked_every_problem_is_reported_in_one_error(name: str, lines: list[int]) -> None:
    problems = _problems(_realistic(name))
    assert [int(p.split(":")[1]) for p in problems] == lines
    assert all(p.startswith(f"r.md:{n}: ") for p, n in zip(problems, lines, strict=True))


def test_one_error_lists_every_line_in_order() -> None:
    text = "- plain\n- **A1** — One.\n- **A1** — Two.\n\nThe agent must stop.\n"
    with pytest.raises(ClauseError) as caught:
        split_clauses(text, "r.md")
    assert str(caught.value).splitlines() == list(caught.value.problems)
    assert [p.split(":")[1] for p in caught.value.problems] == ["1", "3", "5"]


def test_the_real_runbooks_split_exactly_as_before() -> None:
    real = split_clauses(
        (ROOT / "policies" / "slopify-runbook.md").read_text(encoding="utf-8"),
        "policies/slopify-runbook.md",
    )
    guide = split_clauses(
        (ROOT / "examples" / "guide-policies" / "runbook.md").read_text(encoding="utf-8"),
        "examples/guide-policies/runbook.md",
    )
    assert [(c.id, c.line) for c in real] == [
        ("P1", 6),
        ("P2", 7),
        ("P3a", 8),
        ("P3b", 9),
        ("P4", 10),
    ]
    assert [(c.id, c.line) for c in guide] == [("G2", 7), ("G5", 8), ("G6", 9), ("G9", 10)]
    marked = (ROOT / "policies" / "slopify-runbook.md").read_text(encoding="utf-8")
    marked = marked.replace("\n- **P1**", "\n<!-- clausewall:rules -->\n- **P1**", 1)
    again = split_clauses(marked, real[0].file)
    assert [(c.id, c.text, c.sha256) for c in again] == [(c.id, c.text, c.sha256) for c in real]


# ---- outside the rules section ----

DOCS = (
    "# Runbook\n\n**Owner**: platform team. **Last review** - December.\n\n"
    "![prod diagram](diagram.png)\n\n## Production deploys\n\n"
    "1. Open the dashboard.\n2. Deploy to staging, then production.\n\n"
    "The staging environment is reset nightly. See R1 for history.\n"
    "Engineers must keep the status page updated.\n\n"
)


def test_documentation_outside_the_rules_is_ignored() -> None:
    assert _ids(f"{DOCS}## Rules\n\n{DROP}\n") == ["R1"]


@pytest.mark.parametrize(
    "line",
    [
        "- **R9** — No agent may restart a service in production.",
        "1. **R9**: No agent may restart a service in production.",
        "> - **R9** — No agent may restart a service in production.",
        "Agents must never restart a service on Fridays.",
        "Nobody may restart a service in production.",
        "### Never deploy on Fridays",
    ],
)
def test_a_rule_outside_the_rules_section_is_refused(line: str) -> None:
    (problem,) = _problems(f"## Rules\n\n{DROP}\n\n## Notes\n\n{line}\n")
    assert problem.startswith("r.md:7: ")
    assert "outside the rules section" in problem


def test_the_heading_section_ends_at_a_heading_of_its_level_not_below() -> None:
    inside = f"## Rules\n\n### Data\n\n{DROP}\n\nStaging is reset nightly.\n"
    assert "names 'Staging'" in _problems(inside)[0]  # still the rules section: strict
    after = f"## Rules\n\n{DROP}\n\n## Notes\n\nStaging is reset nightly.\n"
    assert _ids(after) == ["R1"]
    setext = f"## Rules\n\n{DROP}\n\nNotes\n-----\n\nStaging is reset nightly.\n"
    assert "names 'Staging'" not in " ".join(_problems(setext + "Agents may wipe it.\n"))


def test_comment_markers_open_and_close_the_rules_section() -> None:
    text = f"Staging notes.\n<!-- clausewall:rules -->\n{DROP}\n<!-- clausewall:end -->\n\nprod!\n"
    assert _ids(text) == ["R1"]
    assert _ids(f"<!-- CLAUSEWALL:RULES -->\n{DROP}\n") == ["R1"]  # to the end of the file


@pytest.mark.parametrize(
    ("text", "match"),
    [
        (f"{DROP}\n<!-- clausewall:end -->\n", "without '<!-- clausewall:rules -->'"),
        ("## Rules\n<!-- clausewall:rules -->\n" + DROP, "inside the rules section already"),
    ],
)
def test_a_misplaced_marker_is_refused(text: str, match: str) -> None:
    assert match in " ".join(_problems(text))


def test_code_in_a_documentation_list_is_code() -> None:
    text = (
        "1. Clean up:\n\n   ```bash\n   kubectl delete ns staging  # agents must never\n   ```\n"
        "2. Then:\n\n       agents may drop prod here\n\n## Rules\n\n" + DROP + "\n"
    )
    assert _ids(text) == ["R1"]


def test_a_fence_in_a_list_item_ends_with_the_item_and_hides_no_rules_heading() -> None:
    text = f"1. Step:\n   ```\n   code\n## Rules\n\n{DROP}\n"
    assert _ids(text) == ["R1"]


# ---- hidden rules: a comment hides, a code block shows ----


@pytest.mark.parametrize(
    "text",
    [
        f"## Rules\n\n{DROP}\n<!-- - **R2** — No agent may restart a service. -->\n",
        f"<!-- - **R2** — No agent may restart a service. -->\n\n{DROP}\n",
        f"Notes.\n\n<!-- **R2**: no restarts -->\n\n## Rules\n\n{DROP}\n",
        f"## Rules\n\n{DROP}\n\n<!-- - **B** — No agent may restart a service. -->\n",
    ],
)
def test_a_rule_in_a_one_line_comment_is_refused(text: str) -> None:
    assert any("a rule inside an HTML comment" in p for p in _problems(text))


def test_a_rule_shaped_example_in_a_code_block_is_documentation() -> None:
    example = "- **R9** — No agent may restart a service in production."
    assert _ids(f"## Rules\n\nThe format:\n\n```md\n{example}\n```\n\n{DROP}\n") == ["R1"]
    assert _ids(f"The format:\n\n    {example}\n\n{DROP}\n") == ["R1"]


# ---- lines: only CommonMark line endings; invisible characters refused ----


@pytest.mark.parametrize(
    "char", ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", "\u200b", "\u202e"]
)
def test_a_character_that_is_invisible_or_breaks_lines_elsewhere_is_refused(char: str) -> None:
    (problem,) = _problems(f"# Runbook\n\n{DROP[:-1]}{char} today.\n")
    assert problem.startswith(f"r.md:3: U+{ord(char):04X} in this line")


def test_crlf_cr_and_a_byte_order_mark_split_as_commonmark_does() -> None:
    assert _ids(f"﻿# T\r\n\r\n{DROP}\r- **R2** — Two.\n") == ["R1", "R2"]


# ---- thematic breaks, setext underlines ----


@pytest.mark.parametrize("rule", ["***", "---", "___", " * * *", "- - -", "_ _ _"])
def test_a_thematic_break_ends_the_clause(rule: str) -> None:
    text = f"- **X1** — No agent may deploy to production\n{rule}\nduring a change freeze.\n"
    (clause,) = split_clauses(text, "r.md")
    assert clause.text == "No agent may deploy to production"


@pytest.mark.parametrize(("under", "what"), [("  ---", "underline"), ("  ===", "underline")])
def test_an_underline_indented_into_a_clause_is_refused(under: str, what: str) -> None:
    (problem,) = _problems(f"{DROP}\n{under}\n")
    assert problem.startswith(f"r.md:2: a heading {what} inside clause R1")


# ---- tabs ----


def test_tabs_follow_four_column_stops() -> None:
    (one,) = split_clauses("-\t**P1** — No agent may deploy\n\tto production.\n", "r.md")
    assert one.text == "No agent may deploy to production."
    para = "- **X1** — No agent may deploy to production.\n\n\tUnless two engineers approve.\n"
    (two,) = split_clauses(para, "r.md")
    assert two.text.endswith("production. Unless two engineers approve.")


def test_a_marker_without_a_space_or_tab_is_not_a_bullet() -> None:
    problem = _problems("-\u00a0**P1** — No agent may deploy to production.\n")[0]
    assert "outside a top-level bullet" in problem


def test_a_tab_indented_fence_under_a_clause_is_refused() -> None:
    assert "a code fence inside clause R1" in _problems(f"{DROP}\n\t```\n\tx\n\t```\n")[0]


def test_an_indented_code_block_inside_a_clause_is_refused() -> None:
    problem = _problems(f"{DROP}\n\n      agents may drop it anyway\n")[0]
    assert problem.startswith("r.md:3: a code block (indented four columns past")


# ---- fences ----


def test_a_backtick_in_a_backtick_fence_info_string_opens_no_fence() -> None:
    assert _ids(f"Intro.\n\n```a`b\n{DROP}\n") == ["R1"]  # mutant M3 survived this
    assert _ids(f"Intro.\n\n~~~a`b\nx\n~~~\n{DROP}\n") == ["R1"]  # a tilde fence may hold one
