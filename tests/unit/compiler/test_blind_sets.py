"""The two blind sets: sentences by writers who never saw the project, its grammar or its tests.

Each file in ``tests/corpus`` is its writer's own, byte for byte, frozen before the grammar was run
on it, and each was run once. Blind results, clear sentences read / read wrongly / unclear refused:

- ``blind_first.yaml``: 14 of 85 / 0 / 35 of 35. It was then used to widen the grammar, so what it
  reads now is a development number.
- ``blind_second.yaml``, by another writer, after that: 41 of 85 / 0 / 35 of 35. Nothing was tuned
  on it, so ``read_now`` is still its blind result. Whoever widens the grammar with it says so here.
"""

import hashlib
from dataclasses import dataclass

import pytest
import yaml

from clausewall.compiler.ambiguity import Refusal
from tests.unit.compiler.test_held_out import ROOT, meaning, parse


@dataclass(frozen=True)
class BlindSet:
    name: str
    sha256: str
    read_now: int  # of 85 clear sentences

    @property
    def data(self) -> bytes:
        return (ROOT / "tests" / "corpus" / self.name).read_bytes()

    @property
    def entries(self) -> list[tuple[str, str]]:
        return [(text, expected) for text, expected in yaml.safe_load(self.data)]

    @property
    def clear(self) -> list[tuple[str, str]]:
        return [entry for entry in self.entries if not entry[1].startswith("refuse")]

    @property
    def unclear(self) -> list[str]:
        return [text for text, expected in self.entries if expected.startswith("refuse")]


FIRST = BlindSet(
    "blind_first.yaml", "b83a5e00ff9baec76be58302c9556809542e24c36df79d2705bc6445fb12cd9a", 51
)
SECOND = BlindSet(
    "blind_second.yaml", "a65a0e9becedd5517796b40ac9a6b67b16c368e43b1ad18ae0ae3b4d4620ac15", 41
)
SETS = (FIRST, SECOND)
each_set = pytest.mark.parametrize("blind", SETS, ids=lambda s: s.name)


def same_notation(said: str) -> tuple[str, str, frozenset[str], frozenset[str]]:
    """A meaning with the lists as sets: the writer's order and capitals are not the rule's."""
    kind, who, actions, tiers = (part.strip() for part in said.split(";"))
    return kind, who, frozenset(actions.lower().split(",")), frozenset(tiers.split(","))


@each_set
def test_the_file_is_the_writers_own(blind: BlindSet) -> None:
    assert hashlib.sha256(blind.data).hexdigest() == blind.sha256
    assert (len(blind.clear), len(blind.unclear)) == (85, 35)


@pytest.mark.parametrize(
    ("text", "expected"), [e for s in SETS for e in s.clear], ids=lambda v: v[:50]
)
def test_no_blind_sentence_is_read_wrongly(text: str, expected: str) -> None:
    result = parse(text)
    if not isinstance(result, Refusal):
        assert same_notation(meaning(result)) == same_notation(expected)


@pytest.mark.parametrize("text", [t for s in SETS for t in s.unclear], ids=lambda v: v[:50])
def test_no_unclear_blind_sentence_is_accepted(text: str) -> None:
    assert isinstance(parse(text), Refusal)


@each_set
def test_the_share_of_the_clear_ones_read_now(blind: BlindSet) -> None:
    read = sum(not isinstance(parse(text), Refusal) for text, _ in blind.clear)
    assert read == blind.read_now
