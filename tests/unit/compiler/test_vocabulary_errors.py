"""A vocabulary entry that could never be read is an error when the vocabulary is loaded."""

import pytest
import yaml

from clausewall.compiler.lexicon import LEXICON_PATH, Lexicon, LexiconError, parse_lexicon


def load(text: str) -> Lexicon:
    core = yaml.safe_load(LEXICON_PATH.read_text(encoding="utf-8"))
    return parse_lexicon(core, yaml.safe_load(text))


@pytest.mark.parametrize(
    ("vocabulary", "word", "becomes"),
    [
        ("{verbs: [scale], objects: [deployment]}", "deployment", "deploy"),
        ("{verbs: [scale], objects: [db]}", "db", "database"),
        ("{verbs: [read], objects: [hr record]}", "hr", "hour"),
        ("{verbs: [apply], objects: [updates]}", "updates", "update"),
        ("{verbs: [signoff], objects: [invoice]}", "signoff", "approval"),
        ("{verbs: [x], objects: [y], actions: {t: [pause all deployments]}}", "deployments",
         "deploy"),
        ("{calendars: {c: [db maintenance]}}", "db", "database"),
    ],
)  # fmt: skip
def test_a_word_the_core_rewrites_is_a_load_error(vocabulary, word, becomes) -> None:
    with pytest.raises(LexiconError) as error:
        load(vocabulary)
    assert f"'{word}'" in str(error.value)
    assert f"'{becomes}'" in str(error.value)


@pytest.mark.parametrize(
    ("vocabulary", "where"),
    [
        ('{verbs: [purge], objects: [queue], forms: {purge: "purges"}}', "forms: purge"),
        ("{verbs: [purge], objects: [queue], forms: {purge: 3}}", "forms: purge"),
        ("{verbs: [purge], objects: [queue], forms: {purge: {a: b}}}", "forms: purge"),
        ("{verbs: purge, objects: [queue]}", "verbs"),
        ("{verbs: [purge], objects: queue}", "objects"),
        ("{verbs: [purge], objects: [queue], actions: {t: purge a queue}}", "actions: t"),
        ("{calendars: {freeze: change freeze}}", "calendars: freeze"),
        ("{verbs: [purge], actions: [purge]}", "actions"),
    ],
)
def test_a_value_that_is_not_a_list_is_a_load_error(vocabulary: str, where: str) -> None:
    with pytest.raises(LexiconError, match=where):
        load(vocabulary)


def test_ordinary_entries_still_load() -> None:
    lexicon = load(
        "{verbs: [purge], objects: [queue], forms: {purge: [purges, purged]}, "
        "actions: {purge_queue: [purge a queue]}}"
    )
    assert lexicon.lemmas["purges"] == "purge"
    assert load("{verbs: [purge], forms: {purge: }}").verbs == {"purge"}
