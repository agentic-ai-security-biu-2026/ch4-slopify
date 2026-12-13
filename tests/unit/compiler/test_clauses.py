from pathlib import Path

import pytest

from clausewall.compiler.clauses import ClauseError, read_clauses, split_clauses

ROOT = Path(__file__).resolve().parents[3]
RUNBOOK = ROOT / "policies" / "slopify-runbook.md"


def test_real_runbook() -> None:
    clauses = read_clauses(RUNBOOK, ROOT)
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
