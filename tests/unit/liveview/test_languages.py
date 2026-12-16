"""Both languages of the page hold the same texts, and the server's fixed texts are translated."""

import re
from pathlib import Path

import pytest

from clausewall.compiler.clauses import split_clauses
from clausewall.gateway.tool_call import (
    MISSING_EVIDENCE,
    UNKNOWN_KIND_MISSING,
    UNREADABLE_MISSING,
    UNSCOPED_MISSING,
)
from clausewall.liveview import sentences, witnessed

ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / "clausewall" / "liveview" / "static"
LANG = (STATIC / "lang.js").read_text(encoding="utf-8")
VIEW = (STATIC / "view.js").read_text(encoding="utf-8")
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")
TEXT = LANG.partition("const TEXT = {")[2].partition("\n  };")[0]
ENTRIES = re.findall(r'^    (\w+): \["([^"]*)",\s+"([^"]*)"\],$', TEXT, re.MULTILINE)
KEYS = {key for key, _, _ in ENTRIES}
RUNBOOK = ROOT / "policies" / "slopify-runbook.md"
SERVER_TEXTS = [
    *MISSING_EVIDENCE.values(),
    UNKNOWN_KIND_MISSING,
    UNREADABLE_MISSING,
    UNSCOPED_MISSING,
    sentences.NO_BUNDLE,
    sentences.OTHER_BUNDLE,
    sentences.NOT_A_RULE,
    sentences.DIFFERS,
    sentences.NOT_IN_RUNBOOK,
    witnessed.NO_KEY,
    witnessed.NO_STATEMENT,
]


def _placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{\d\}", text))


def test_every_text_has_both_languages_and_the_same_values() -> None:
    assert len(ENTRIES) == len(re.findall(r"^    \w+: \[", TEXT, re.MULTILINE)) > 50
    for key, english, hebrew in ENTRIES:
        assert hebrew, key
        assert _placeholders(english) == _placeholders(hebrew), key


def test_every_text_the_page_asks_for_exists() -> None:
    asked = set(re.findall(r'data-t="(\w+)"', PAGE)) | set(re.findall(r'\bt\("(\w+)"', VIEW))
    assert len(asked) > 40
    assert asked <= KEYS


def test_no_local_name_hides_the_language_functions() -> None:
    """A local ``t`` once made every decision row throw, which left the feed empty."""
    assert len(re.findall(r"\b(?:const|let) (?:t|server|rule|paint)\b", VIEW)) == 0
    assert VIEW.count("const { t, server, rule, paint } = window.ClausewallLang;") == 1


@pytest.mark.parametrize("text", SERVER_TEXTS)
def test_a_fixed_text_of_the_server_is_translated_by_its_exact_wording(text: str) -> None:
    assert f'["{text}",' in LANG


def test_every_rule_of_the_runbook_is_translated_by_its_exact_wording() -> None:
    rules = split_clauses(RUNBOOK.read_text(encoding="utf-8"), RUNBOOK.name)
    assert len(rules) == 5
    for rule in rules:
        assert f'["{rule.text}",' in LANG, rule.id


def test_the_signed_sentence_is_shown_in_both_languages() -> None:
    """A translation is not what the engineer signed: it is shown beside the sentence, marked."""
    assert 'el("div", "signed", clause.text)' in VIEW
    assert 't("translation") + rule(clause.text)' in VIEW
