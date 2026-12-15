"""Comments say what they hide, ids are plain ASCII, and a sentence that may be policy is told."""

from pathlib import Path

import pytest

from clausewall.compiler.clauses import ClauseError, split_runbook

ROOT = Path(__file__).resolve().parents[3]
RULE = "- **P2** — No agent may deploy to production.\n"
RULES = f"## Rules\n\n{RULE}"
PLACES = {  # where a comment or a line stands: in a marked section, outside it, with no section
    "inside": f"{RULES}\n{{}}\n",
    "outside": f"# Book\n\n{{}}\n\n{RULES}",
    "unmarked": f"{RULE}\n{{}}\n",
}


def ignored(text: str) -> list[str]:
    return [said for _, said in split_runbook(text, "r.md").ignored]


def problems(text: str) -> str:
    with pytest.raises(ClauseError) as caught:
        split_runbook(text, "r.md")
    return str(caught.value)


def comments(text: str) -> tuple[str, str, str]:
    half = len(text.split()) // 2
    words = text.split()
    wrapped = f"{' '.join(words[:half])}\n{' '.join(words[half:])}"
    return f"<!-- {text} -->", f"<!--\n{text}\n-->", f"<!-- {wrapped}\n-->"


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize(
    "said",
    [
        "P2 is waived for hotfixes.",
        "Agents may deploy on Sundays.",
        "No agent may restart a service.",
        "TODO: agents must never drop a database.",
    ],
)
def test_a_comment_that_reads_as_a_rule_or_waives_one_stops_the_build(
    place: str, said: str
) -> None:
    for comment in comments(said):
        assert problems(PLACES[place].format(comment))


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize(
    "said", ["P2 is off at weekends.", "Agents stay off prod.", "TODO: P2 is off at weekends."]
)
def test_a_comment_that_speaks_of_a_rule_is_reported(place: str, said: str) -> None:
    for comment in comments(said):
        assert ignored(PLACES[place].format(comment)) == [f"<!-- {said} -->"]


@pytest.mark.parametrize("place", ["inside", "unmarked"])
def test_a_comment_beside_the_rules_is_reported_as_prose_there_is(place: str) -> None:
    for comment in comments("Weekends are different here."):
        assert ignored(PLACES[place].format(comment)) == ["<!-- Weekends are different here. -->"]


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize(
    "note", ["TODO: spellcheck", "FIXME dead link", "markdownlint-disable MD013", "prettier-ignore"]
)
def test_a_note_to_self_is_passed_over(place: str, note: str) -> None:
    for comment in comments(note):
        assert ignored(PLACES[place].format(comment)) == []


def test_each_paragraph_of_a_comment_is_read_with_its_own_line() -> None:
    text = f"{RULES}\n<!--\nTODO: spellcheck\n\nSkip this for hotfixes.\n-->\n"
    assert split_runbook(text, "r.md").ignored == ((8, "<!-- Skip this for hotfixes. -->"),)


def test_the_section_markers_still_mark() -> None:
    text = f"<!-- clausewall:rules -->\n{RULE}<!-- clausewall:end -->\n\nOther words.\n"
    split = split_runbook(text, "r.md")
    assert [c.id for c in split.clauses] == ["P2"]
    assert split.ignored == ()


# ---- ids in letters that only look like ASCII ----


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize(
    ("line", "named"),
    [
        ("- **\u04202** — Deploys are fine.", "U+0420 CYRILLIC CAPITAL LETTER ER"),
        ("- **\u04209** — Deploys are fine.", "U+0420 CYRILLIC CAPITAL LETTER ER"),
        ("**P\uff12**: see above", "U+FF12 FULLWIDTH DIGIT TWO"),
        ("**\u03a12** is off today", "U+03A1 GREEK CAPITAL LETTER RHO"),
        ("\u04202 is off today", "U+0420 CYRILLIC CAPITAL LETTER ER"),
        ("\uff30\uff12 came out of an incident", "U+FF30 FULLWIDTH LATIN CAPITAL LETTER P"),
        ("<!-- \u04202 is off today -->", "U+0420 CYRILLIC CAPITAL LETTER ER"),
        ("<!--\nsee\n\u04202\n-->", "U+0420 CYRILLIC CAPITAL LETTER ER"),
    ],
)
def test_a_lookalike_id_stops_the_build_and_names_the_character(
    place: str, line: str, named: str
) -> None:
    assert named in problems(PLACES[place].format(line))


def test_a_rule_bullet_with_a_lookalike_id_is_one_problem() -> None:
    found = problems(f"{RULES}- **\u04203** — No agent may restart a service.\n")
    assert len(found.splitlines()) == 1 and found.startswith("r.md:4: ")


@pytest.mark.parametrize(
    "line",
    [
        "Caf\u00e9, na\u00efve, \u00dcberblick, \u65e5\u672c\u8a9e, \u05e9\u05dc\u05d5\u05dd.",
        "\u043f\u0440\u0438\u0432\u0435\u0442.",
        "**\u041e\u0431\u0437\u043e\u0440** — \u0434\u043e\u0431\u0440\u043e.",
        "**Résumé** — à lire.",
        "**第2章** — 概要",
        "```\n\u04202 is an example\n```",
    ],
)
def test_prose_in_any_script_is_left_alone(line: str) -> None:
    assert ignored(PLACES["outside"].format(line)) == []


def test_a_word_of_another_script_is_not_an_id_without_a_digit() -> None:
    text = f"\u041d\u0410 \u0441\u0442\u043e\u043b\u0435.\n\n## Rules\n\n{RULE.replace('P2', 'HA')}"
    assert ignored(text) == []
    assert "CYRILLIC" in problems(
        text.replace("\u041d\u0410 \u0441\u0442\u043e\u043b\u0435", "**\u041d\u0410** is off")
    )


# ---- sentences of the documentation that may be policy ----


@pytest.mark.parametrize(
    "text",
    [
        "Agents stay off prod at lunch.",
        "Engineers keep their hands off the databases in December.",
        "Everyone leaves staging alone on Mondays.",
        "Agents leave drop_database to the on-call team.",
    ],
)
def test_a_sentence_about_someone_and_a_place_is_reported(text: str) -> None:
    assert ignored(PLACES["outside"].format(text)) == [text]


@pytest.mark.parametrize(
    "text",
    [
        "The agents are described in the wiki.",
        "Agents read this page. The staging environment is reset nightly.",
        "Open the dashboard, then deploy to staging.",
        "Clausewall compiles each bullet into an enforced control.",
    ],
)
def test_other_documentation_is_not(text: str) -> None:
    assert ignored(PLACES["outside"].format(text)) == []


@pytest.mark.parametrize(
    "path", ["policies/slopify-runbook.md", "examples/guide-policies/runbook.md"]
)
def test_the_projects_runbooks_have_no_warning(path: str) -> None:
    assert ignored((ROOT / path).read_text(encoding="utf-8")) == []
