"""The rules section of a runbook: what marks it, and what inside it is refused, never skipped.

- a heading that only resembles a rules heading ("Rules for agents", "Policy", "Guardrails")
  does not mark the section; when such a runbook is refused, the first problem says to rename it;
- raw HTML blocks (``<div hidden>``, ``<details>``) inside the rules section are refused, as
  comments already are; an autolink line is not HTML;
- in a marked rules section, a line outside any bullet that holds a verb of the policy set's
  vocabulary is refused; an unmarked runbook is read as before;
- the build passes the set's verbs and their forms to the splitter.
"""

from pathlib import Path

import pytest

from clausewall.compiler.build import load_inputs
from clausewall.compiler.clauses import ClauseError, split_clauses
from clausewall.compiler.lexicon import verb_words

ROOT = Path(__file__).resolve().parents[2]
RULE = "- **P1** — No agent may deploy to production.\n"
VERBS = frozenset({"pause", "pauses", "paused", "pausing"})


def problems(text: str, verbs: frozenset[str] = frozenset()) -> tuple[str, ...]:
    with pytest.raises(ClauseError) as caught:
        split_clauses(text, "r.md", verbs)
    return caught.value.problems


def ids(text: str, verbs: frozenset[str] = frozenset()) -> list[str]:
    return [c.id for c in split_clauses(text, "r.md", verbs)]


# ---- headings ----


@pytest.mark.parametrize(
    "heading", ["Rules for agents", "Agent rules", "Policy", "Policies", "Guardrails"]
)
def test_a_lookalike_heading_does_not_mark_the_section_and_says_to_rename(heading: str) -> None:
    text = f"# Ops\n\nThe staging environment is reset nightly.\n\n## {heading}\n\n{RULE}"
    (first,) = problems(text)
    assert first.startswith("r.md:3: ")
    assert f"the heading '{heading}' at line 5 does not mark one: rename it '## Rules'" in first


@pytest.mark.parametrize("heading", ["Rules", "Clausewall rules", "RULES"])
def test_the_rules_headings_mark_the_section(heading: str) -> None:
    text = f"# Ops\n\nThe staging environment is reset nightly.\n\n## {heading}\n\n{RULE}"
    assert ids(text) == ["P1"]


def test_a_lookalike_heading_in_a_runbook_that_compiles_changes_nothing() -> None:
    assert ids(f"## Policy\n\n{RULE}") == ["P1"]


# ---- raw HTML ----


@pytest.mark.parametrize(
    "block",
    [
        "<div hidden>\n\n- **P2** — No agent may drop a database on staging.\n\n</div>\n",
        "<details>\n\n- **P2** — No agent may drop a database on staging.\n\n</details>\n",
        "<details><summary>More</summary>\n\nNothing here.\n\n</details>\n",
        "<section>\n\n</section>\n",
    ],
)
def test_raw_html_in_the_rules_section_is_refused(block: str) -> None:
    found = problems(f"## Rules\n\n{RULE}\n{block}")
    assert found and all("raw HTML in the rules section" in p for p in found)


def test_raw_html_outside_the_rules_section_is_documentation() -> None:
    text = f"## Notes\n\n<details>\n\nSee the wiki.\n\n</details>\n\n## Rules\n\n{RULE}"
    assert ids(text) == ["P1"]


def test_an_autolink_line_is_not_html() -> None:
    assert ids(f"## Rules\n\n{RULE}\n<https://wiki.example/rules>\n") == ["P1"]


# ---- a catalog verb outside any bullet ----


def test_a_catalog_verb_in_a_marked_section_is_refused() -> None:
    (found,) = problems(f"## Rules\n\n{RULE}\nPausing is fine.\n", VERBS)
    assert found.startswith("r.md:5: ") and "names 'Pausing'" in found


def test_a_catalog_verb_between_markers_is_refused() -> None:
    text = f"<!-- clausewall:rules -->\n{RULE}\nPause first.\n<!-- clausewall:end -->\n"
    assert problems(text, VERBS)


def test_a_catalog_verb_outside_the_section_or_unmarked_is_not_new() -> None:
    assert ids(f"## Notes\n\nPause first.\n\n## Rules\n\n{RULE}", VERBS) == ["P1"]
    assert ids(f"{RULE}\nPause first.\n", VERBS) == ["P1"]  # unmarked: read as before


def test_the_build_gives_the_splitter_every_form_of_the_sets_verbs() -> None:
    inputs = load_inputs(ROOT, Path("policies/slopify-runbook.md"), Path("policies"))
    words = verb_words(inputs.lexicon)
    assert {"restart", "restarted", "restarting", "deploying", "dropping", "deletes"} <= words
    assert "may" not in words and "agent" not in words
