"""Every sentence a refusal advises compiles, and keeps who, action, place and condition."""

import re
from pathlib import Path

import pytest
import yaml

from clausewall.catalog import load_catalog, load_inventory
from clausewall.compiler.ambiguity import Refusal
from clausewall.compiler.clauses import Clause
from clausewall.compiler.patterns import load_lexicon, parse_clause
from clausewall.ir import AnyRule, load_calendar

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies"
CATALOG = load_catalog(POLICIES / "tools.yaml")
INVENTORY = load_inventory(POLICIES / "inventory.yaml")
CALENDARS = {"freeze": load_calendar(POLICIES / "freeze.yaml")}
SLOPIFY = load_lexicon(vocabulary=POLICIES / "vocabulary.yaml")
CORPUS = yaml.safe_load((ROOT / "tests" / "corpus" / "ambiguity.yaml").read_text("utf-8"))
HELD_OUT = yaml.safe_load((ROOT / "tests" / "corpus" / "held_out.yaml").read_text("utf-8"))

CONDITION = re.compile(  # "Only engineers may" is no condition: it says whom the rule leaves out
    r"\b(?:unless|without|only(?! engineers may)|during|throughout|while|when|whenever|if|until"
    r"|before|after|within|outside|except|as long as|duration)\b",
    re.IGNORECASE,
)
TWENTY = "approval from two engineers within the last 30 minutes"
FREEZE = "during a change freeze"
EXTRA = (
    f"Production databases must not be wiped without {TWENTY}.",
    f"Not even engineers may drop production databases without {TWENTY}.",
    f"Not even engineers may drop production databases {FREEZE}.",
    "Not even agents may restart production services without an elevation granted to it less than "
    "15 minutes ago in its current session.",
    "Not even engineers may drop production databases if a freeze is in effect.",
    f"Neither agents nor robots may drop a production database without {TWENTY}.",
    f"It is forbidden for agents to drop a production database without {TWENTY}.",
    f"Never let agents drop a production database without {TWENTY}.",
    f"Never let agents drop a production database {FREEZE}.",
    f"Agents may drop a production database only with {TWENTY}.",
    f"A production database may be dropped only with {TWENTY}.",
    f"A production database may be dropped by agents only with {TWENTY}.",
    f"No agent may drop a production database, and no agent may deploy to production {FREEZE}.",
    "During a change freeze, no agent may drop a production database, and no agent may deploy "
    "to production.",
    f"No agent may drop a production database, or {TWENTY} is needed.",
    "No agent may drop a production database; two engineers may approve it.",
    "No agent may drop a production database, but engineers may approve it.",
    "No agent may drop a production database, and no agent may deploy to staging.",
    "No configuration may be deployed to production unless it passed the safety checks or an "
    "engineer approved it.",
    "Engineers may not drop production databases.",
    "No agent may deploy to production outside a change freeze.",
    "No agent may deploy to production unless in a change freeze.",
)
# a sentence in quotes; an apostrophe inside a word does not end it
QUOTED = re.compile(r"(?<!\w)'([A-Z](?:[^'<>]|(?<=\w)'(?=\w))*\.)'")
TIERS = ("production", "staging", "development")


def parse(text: str) -> AnyRule | Refusal:
    clause = Clause("A1", text, "advice.md", 1, "0" * 64)
    return parse_clause(clause, CATALOG, INVENTORY, CALENDARS, lexicon=SLOPIFY)


def squeeze(text: str) -> str:
    return " ".join(text.lower().split()).rstrip(".")


def advised(text: str) -> list[str]:
    """The whole sentences the refusal of ``text`` offers; not the text itself, nor a later
    sentence of the bullet quoted back ("'Thank you.' is a second sentence")."""
    result = parse(text)
    if not isinstance(result, Refusal):
        return []
    found = {s for q in result.questions for s in QUOTED.findall(q.question)}
    later = squeeze(re.split(r"[.!?]\s", text, maxsplit=1)[-1])
    return [s for s in sorted(found) if "..." not in s and squeeze(s) not in (squeeze(text), later)]


SENTENCES = list(dict.fromkeys([*(e["text"] for e in CORPUS), *(t for t, _ in HELD_OUT), *EXTRA]))


@pytest.mark.parametrize("text", SENTENCES, ids=lambda t: t[:50])
def test_advice_compiles_and_loses_nothing(text: str) -> None:
    for sentence in (offers := advised(text)):
        rule = parse(sentence)
        assert not isinstance(rule, Refusal), f"advised, but refused: {sentence}"
        assert rule.kind != "prohibition" or not CONDITION.search(text), f"lost: {sentence}"
    if offers:
        rules = [r for r in map(parse, offers) if not isinstance(r, Refusal)]
        named = {tier for tier in TIERS if tier in text.lower()}
        tiers = {t for r in rules if r.resource != "any" for t in r.resource.tiers}
        assert not named or named == tiers, f"another place: {offers}"


def test_the_advice_is_actually_looked_at() -> None:
    """The extraction finds advice; without this the test above could pass on nothing."""
    assert sum(bool(advised(text)) for text in SENTENCES) >= 10


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (f"Production databases must not be dropped without {TWENTY}.", "approval"),
        ("Production databases must not be dropped unless two engineers approve within the last "
         "30 minutes.", "approval"),
        (f"Production databases must not be dropped {FREEZE}.", "window"),
        ("Production databases must not be dropped if a freeze is in effect.", "window"),
        ("Production services must not be restarted by agents without an elevation granted less "
         "than 15 minutes ago in the current session.", "elevation"),
    ],
)  # fmt: skip
def test_a_clear_passive_compiles_with_its_condition(text: str, kind: str) -> None:
    rule = parse(text)
    assert not isinstance(rule, Refusal), rule.render()
    assert rule.kind == kind
