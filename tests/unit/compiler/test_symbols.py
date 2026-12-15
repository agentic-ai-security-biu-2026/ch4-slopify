"""A symbol the grammar does not read is named and refused, never dropped."""

import pytest

APPROVAL = (
    "Deploying to production requires approval from {who}, other than the requester, given "
    "within the last {age}."
)


@pytest.mark.parametrize(
    ("who", "symbol"),
    [
        (">1 engineer", ">"),
        ("> 1 engineer", ">"),
        ("<2 engineers", "<"),
        ("<= 2 engineers", "<="),
        ("\u22652 engineers", "\u2265"),
        ("\u2264 2 engineers", "\u2264"),
        ("1/2 engineers", "/"),
        ("1\uff0f2 engineers", "\uff0f"),
        ("one/two engineers", "/"),
        ("2+ engineers", "+"),
        ("2% engineers", "%"),
        ("~2 engineers", "~"),
        ("-2 engineers", "-"),
        ("2 (different) engineers", "("),
        ("1.5 engineers", "."),
        ("#2 engineers", "#"),
        ("2\u00b1 engineers", "\u00b1"),
    ],
)
def test_a_symbol_in_the_approvers_is_refused_by_name(grammar, who: str, symbol: str) -> None:
    asked = grammar.asked(APPROVAL.format(who=who, age="30 minutes"))
    assert "[symbol]" in asked
    assert f"'{symbol}'" in asked
    assert "in words" in asked


@pytest.mark.parametrize("age", [">30 minutes", "~30 minutes", "-30 minutes", "15+ minutes"])
def test_a_symbol_in_the_age_is_refused(grammar, age: str) -> None:
    text = APPROVAL.format(who="two different engineers", age=age)
    assert "[symbol]" in grammar.asked(text)


@pytest.mark.parametrize(
    "where",
    [
        "!production", "! production", "!= production", "\u2260 production", "\u00acproduction",
        "~production", "-production", "<> production", "`!production`", "production*",
        "production?", "production!", "production...", "production\u2026", "production \\",
        '"production"', "\u201cproduction\u201d", "'production'", "production & staging",
        "production/staging", "production \u2014 staging", "production \u2013 staging",
        "production @ night", "production = staging", "production; staging", "production: staging",
        "production (staging)", "non\u2011production", "production ; ", "$production",
        "_production", "production^", "production|staging", "{production}", "production -- staging",
        "production &amp; staging", "production\u00ac", "\u2717production", "production \u274c",
    ],
)  # fmt: skip
def test_a_symbol_at_the_tier_is_refused(grammar, where: str) -> None:
    assert "[symbol]" in grammar.asked(f"Agents may not write to {where}.")


@pytest.mark.parametrize(
    "text",
    [
        "!Agents may not write to production.",
        "[ ] Agents may not write to production.",
        '"Agents may not write to production."',
        "Agents may (not) write to production.",
        "No agent may deploy to production; unless that exact configuration passed the safety "
        "checks.",
        "During a !change freeze, agents may not deploy to production.",
    ],
)
def test_a_symbol_anywhere_in_the_clause_is_refused(grammar, text: str) -> None:
    assert "[symbol]" in grammar.asked(text)


@pytest.mark.parametrize(
    "text",
    [
        "Agents may not write to production",
        "Agents may not write to **production**.",
        "**Agents may not write to production.**",
        "Agents may *not* write to `production`.",
        "Agents may __not__ write to _production_.",
        "Agents may ***not*** write to production.",
        "Agents can't write to production.",
        "Agents can\u2019t write to production.",
        "No agent may call `db_write` on production.",
    ],
)
def test_emphasis_code_marks_and_apostrophes_are_read(grammar, text: str) -> None:
    assert grammar.rule(text).resource.tiers == ["production"] or grammar.rule(
        text
    ).resource.tiers == ("production",)


def test_the_symbol_question_offers_words(grammar) -> None:
    more = grammar.asked(APPROVAL.format(who=">1 engineer", age="30 minutes"))
    assert "exact number" in more
    tier = grammar.asked("Agents may not write to !production.")
    assert "Name what is meant" in tier
    both = grammar.asked("Agents may not write to production/staging.")
    assert "'or'" in both


@pytest.mark.parametrize(
    "who", ["two three engineers", "2 3 different engineers", "one two engineers"]
)
def test_two_different_numbers_of_approvers_are_refused(grammar, who: str) -> None:
    asked = grammar.asked(APPROVAL.format(who=who, age="30 minutes"))
    assert "more than one number" in asked


def test_two_roles_of_approvers_are_refused(grammar) -> None:
    asked = grammar.asked(APPROVAL.format(who="two agent engineers", age="30 minutes"))
    assert "more than one role" in asked
