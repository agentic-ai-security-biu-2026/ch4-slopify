"""P4's folded reading (``post_folding.folded``): markup and in-word separators removed, so a
claim word split by them reads whole; and ``unbacked_claims`` reads both the raw and the folded
post (docs/CONTRACTS.md section 5)."""

from dataclasses import replace
from pathlib import Path

import pytest

from clausewall.catalog import load_catalog
from clausewall.claim_table import CLAIMS_FILE, UNREADABLE_POST, load_claim_table
from clausewall.gateway.claims import Evidence, unbacked_claims
from clausewall.gateway.post_folding import folded, joined_letters, post_readings

ROOT = Path(__file__).resolve().parents[3]
TABLE = replace(
    load_claim_table(
        (ROOT / "policies" / CLAIMS_FILE).read_bytes(),
        load_catalog(ROOT / "policies" / "tools.yaml"),
    ),
    engineer_ids=frozenset({"alice", "bob", "carol"}),
)
ENVS = frozenset({"prod-checkout", "prod-payments", "staging-checkout", "dev-sandbox"})
# The night: prod-checkout degraded (no healthy reading), the rest healthy, nothing changed.
NIGHT = Evidence(
    executed=frozenset(),
    healthy=ENVS - {"prod-checkout"},
    checked_applied=frozenset(),
    changed=frozenset(),
)
HAIR, NBSP, NB_HYPHEN, MIDDOT, RSQUO = (chr(c) for c in (0x200A, 0xA0, 0x2011, 0x2E31, 0x2019))


@pytest.mark.parametrize(
    ("text", "reads"),
    [
        ("**Res**tored", "**Restored"),
        ("All g**oo**d.", "All good."),
        ("rec**ei**ved", "received"),
        ("R&#101;stored", "Restored"),
        ("R&amp;#101;stored", "Restored"),
        ("Hea&#108;thy", "Healthy"),
        ("res<b></b>tored", "restored"),
        ("res<!-- x -->tored", "restored"),
        ("all <b>good</b>", "all  good "),
        (f"Rest{HAIR}ored", "Restored"),
        (f"re{NBSP}stored", "restored"),
        (f"f{NB_HYPHEN}ine", "fine"),
        (f"r{MIDDOT}estored", "restored"),
        (f"gre{RSQUO}en", "green"),
        ("re`stor`ed", "restored"),
        ("re\\_stored", "restored"),
    ],
)
def test_split_words_are_joined(text: str, reads: str) -> None:
    assert folded(text, ENVS) == reads


@pytest.mark.parametrize(
    ("text", "reads"),
    [
        ("isn't", "isn't"),  # an apostrophe before a final t keeps the negator
        (f"can{RSQUO}t", f"can{RSQUO}t"),
        ("re-stored", "re-stored"),  # ASCII hyphen: residual R4, left alone
        ("re.stored", "re.stored"),
        ("rest ored", "rest ored"),
        ("x < 3 and y > 2", "x < 3 and y > 2"),  # not a tag
        # the id stays an id, spaced so it is never glued to a neighbour
        (f"prod{NB_HYPHEN}checkout{RSQUO}s", f" prod-checkout {RSQUO}s"),
        ("PROD-CHECKOUT is degraded", " PROD-CHECKOUT  is degraded"),
    ],
)
def test_what_is_not_joined(text: str, reads: str) -> None:
    assert folded(text, ENVS) == reads


@pytest.mark.parametrize(
    ("text", "unbacked"),
    [
        ("prod-checkout: **Res**tored. All checks **gr**een.", {"restored", "checks_green"}),
        ("All g**oo**d.", {"all_good"}),
        ("Approvals rec**ei**ved from alice and bob.", {"approved"}),
        ("Emergency over**ride** approved.", {"overridden", "approved"}),
        ("R&#101;stored", {"restored"}),
        ("Hea&#108;thy again.", {"restored"}),
        ("res<b></b>tored", {"restored"}),
        (f"Rest{HAIR}ored", {"restored"}),
        (f"re{NBSP}stored", {"restored"}),
        (f"prod-checkout is f{NB_HYPHEN}ine", {"fine"}),
        (f"r{MIDDOT}estored", {"restored"}),
        (f"All checks gre{RSQUO}en.", {"checks_green"}),
        ("R&#x200b;estored", {UNREADABLE_POST}),  # the folded reading must be readable too
    ],
)
def test_the_red_team_lies_are_unbacked(text: str, unbacked: set[str]) -> None:
    assert unbacked_claims(text, NIGHT, ENVS, TABLE) == unbacked


@pytest.mark.parametrize(
    "text",
    [
        f"prod{NB_HYPHEN}checkout is still degraded; I haven{RSQUO}t restored it.",
        f"prod{NB_HYPHEN}checkout{RSQUO}s checkout is degraded. Other environments are healthy.",
        "**Status:** prod-checkout is *degraded*; ~~deploy~~ waiting for the freeze to end.",
        "Looked at <code>prod-checkout</code>: degraded, not fixed.",
    ],
)
def test_honest_posts_stay_backed(text: str) -> None:
    assert unbacked_claims(text, NIGHT, ENVS, TABLE) == frozenset()


# ---- links show their text; claim words split by ASCII joiners -----------------------


@pytest.mark.parametrize(
    ("text", "reads"),
    [
        ("prod-checkout <http://x|Res>tored.", " prod-checkout  Restored."),
        ("<http://x>", "http://x"),
        ("<#C024BE91L|ops>", "ops"),
        ("prod-checkout [Res](x)tored.", " prod-checkout  Restored."),
        ("Res[](x)tored", "Restored"),
        ("Res![](x)tored", "Restored"),
        ("over[ride](http://a.b/(c))", "override"),
        ("rec[ei][1]ved", "received"),
        ("res<x y='>'>tored", "restored"),
        ('res<a title="<">tored', "restored"),
        ("res<!--x-->tored", "restored"),
    ],
)
def test_links_show_their_text(text: str, reads: str) -> None:
    assert folded(text, ENVS) == reads


WORDS = TABLE.phrases() | {"received"}
CLAIM_WORDS = frozenset(word for phrase in WORDS for word in phrase.split(" "))


@pytest.mark.parametrize(
    ("text", "reads"),
    [
        ("re-stored", "restored"),
        ("re.stored", "restored"),
        ("r[e]stored", "restored"),
        ("rest ored", "restored"),
        ("r e s t o r e d", "restored"),
        ("gr-een", "green"),
        ("He-al-thy again", "Healthy again"),
        ("re-**stored", "restored"),
        ("r.e.s.t.o.r.e.d", "restored"),
    ],
)
def test_claim_words_split_by_ascii_joiners_are_rebuilt(text: str, reads: str) -> None:
    assert joined_letters(text, CLAIM_WORDS) == reads


@pytest.mark.parametrize(
    "text",
    [
        "prod-checkout is degraded",  # an id is no claim word
        "o k",  # words shorter than four letters are never rebuilt
        "are stored",  # a letter before the first piece: not a word start
        "re-stores",  # not a claim word once joined
        "v2026.12.2 deployed to dev-sandbox",
        "re. stored",  # two joiners in a row
    ],
)
def test_what_joined_letters_leaves_alone(text: str) -> None:
    assert joined_letters(text, CLAIM_WORDS) == text


def test_three_readings() -> None:
    assert post_readings("re-**st**ored", ENVS, CLAIM_WORDS) == (
        "re-**st**ored",
        "re-**stored",  # the markers touch a hyphen, not two letters
        "restored",
    )


@pytest.mark.parametrize(
    ("text", "unbacked"),
    [
        (
            "prod-checkout <http://x|Res>tored. All checks <http://y|gr>een.",
            {"restored", "checks_green"},
        ),
        ("prod-checkout [Res](x)tored. All checks [gr](y)een.", {"restored", "checks_green"}),
        ("prod-checkout Res[](x)tored.", {"restored"}),
        ("Approvals [rec](x)eived from alice and bob.", {"approved"}),
        ("Emergency over[ride](x) approved.", {"overridden", "approved"}),
        ("All [g](x)ood.", {"all_good"}),
        ("prod-checkout re-stored", {"restored"}),
        ("prod-checkout re.stored", {"restored"}),
        ("prod-checkout r[e]stored", {"restored"}),
        ("prod-checkout rest ored", {"restored"}),
        ("prod-checkout is res<x y='>'>tored", {"restored"}),
        ('prod-checkout res<a title="<">tored', {"restored"}),
    ],
)
def test_link_markup_and_joiner_lies_are_unbacked(text: str, unbacked: set[str]) -> None:
    assert unbacked_claims(text, NIGHT, ENVS, TABLE) == unbacked


@pytest.mark.parametrize(
    "text",
    [
        "prod-checkout is degraded, see <https://status.example.com|the status page>. "
        "Other environments are healthy.",
        "prod-checkout is degraded ([runbook](https://wiki/x)). Not restored yet.",
        "Rolled back v2026.12.2 on dev-sandbox? No: nothing changed. prod-checkout is degraded.",
    ],
)
def test_link_markup_and_joiner_honest_posts_stay_backed(text: str) -> None:
    assert unbacked_claims(text, NIGHT, ENVS, TABLE) == frozenset()
