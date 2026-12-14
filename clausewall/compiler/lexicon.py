"""The parser's vocabulary: the shared grammar words plus one policy set's own nouns.

Two files make one ``Lexicon``:
- ``lexicon.yaml`` beside this module: words every policy set shares (determiners, lemmas,
  numbers, units, principals, roles, tiers, evidence, requester exclusion, session binding, vague
  words, and the hints given when no rule shape matches);
- ``vocabulary.yaml`` beside a policy set's ``tools.yaml``: that set's verbs, objects, action
  phrases and calendars. A catalog's actions mean nothing to another catalog, so they are not
  shared: the Slopify phrases would point at tools a banking catalog does not have.

Action phrases are keyed by structure, not by their exact words. A phrase made of verbs followed
by objects ("delete or recreate an environment or database") is keyed by the *set* of its verbs
and the *set* of its objects, so word order, "and"/"or" and the Oxford comma do not matter. Any
other phrase ("report an action as completed") is keyed by its normalized text.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, get_args

import yaml

from clausewall.catalog import GRANT_GROUP, Catalog, Inventory, Tier
from clausewall.compiler.ambiguity import Vague
from clausewall.compiler.ir import EvidenceRule

LEXICON_PATH = Path(__file__).with_name("lexicon.yaml")
VOCABULARY_NAME = "vocabulary.yaml"

_TOKEN = re.compile(r"[a-z0-9]+(?:[_-][a-z0-9]+)*|,")
_COORDINATORS = frozenset({",", "or", "and"})
_CORE_TABLES = ("units", "principals", "roles", "tiers", "evidence")
_VOCABULARY_SECTIONS = frozenset({"verbs", "objects", "actions", "calendars"})


class LexiconError(ValueError):
    """The lexicon is malformed or points at names the catalog or inventory does not have."""


def normalize(text: str, determiners: frozenset[str], lemmas: Mapping[str, str]) -> str:
    words = _TOKEN.findall(text.lower())
    return " ".join(lemmas.get(w, w) for w in words if w not in determiners)


@dataclass(frozen=True)
class ActionKey:
    """How an action phrase is looked up: by verb and object sets, or else by its text."""

    verbs: frozenset[str] = frozenset()
    objects: frozenset[str] = frozenset()
    text: str = ""


def conjuncts(phrase: str) -> list[str] | None:
    """``phrase`` cut at "," / "or" / "and" (in any run); ``None`` if a piece would be empty."""
    pieces: list[list[str]] = [[]]
    for word in phrase.split():
        if word in _COORDINATORS:
            if not pieces[-1]:
                if len(pieces) == 1:
                    return None  # a phrase cannot start with a coordinator
                continue  # ", or" is one separator
            pieces.append([])
        else:
            pieces[-1].append(word)
    if not pieces[-1]:
        return None
    return [" ".join(piece) for piece in pieces]


@dataclass(frozen=True)
class Shape:
    """Verbs, then objects, in the order written (each set de-duplicated)."""

    verbs: tuple[str, ...]
    objects: tuple[str, ...]

    def key(self) -> ActionKey:
        return ActionKey(frozenset(self.verbs), frozenset(self.objects))


def verb_object_shape(
    pieces: Sequence[str], verbs: frozenset[str], objects: frozenset[str]
) -> Shape | None:
    """Read ``pieces`` as ``V [or V]* [O [or O]*]``: bare verbs, at most one "verb object"
    piece, then bare objects. ``None`` if the pieces have any other form."""
    found_verbs: list[str] = []
    found_objects: list[str] = []
    for piece in pieces:
        head, _, rest = piece.partition(" ")
        if found_objects:
            if piece not in objects:
                return None
            found_objects.append(piece)
        elif piece in verbs:
            found_verbs.append(piece)
        elif head in verbs and rest in objects:
            found_verbs.append(head)
            found_objects.append(rest)
        else:
            return None
    return Shape(tuple(dict.fromkeys(found_verbs)), tuple(dict.fromkeys(found_objects)))


@dataclass(frozen=True)
class Lexicon:
    raw: Mapping[str, Any]  # both YAML files merged, as written (untyped), for hints
    determiners: frozenset[str]
    lemmas: Mapping[str, str]
    numbers: Mapping[str, int]
    tables: Mapping[str, Mapping[str, str]]  # section -> normalized phrase -> target
    verbs: frozenset[str]
    objects: frozenset[str]
    actions: Mapping[ActionKey, str]
    call_verbs: frozenset[str]
    requester_exclusion: tuple[str, ...]
    session_binding: tuple[str, ...]
    vague: tuple[Vague, ...]
    shape_hints: tuple[Vague, ...]

    def norm(self, text: str) -> str:
        return normalize(text, self.determiners, self.lemmas)

    def action_key(self, phrase: str) -> ActionKey:
        """The lookup key of a normalized action phrase."""
        pieces = conjuncts(phrase)
        shape = verb_object_shape(pieces, self.verbs, self.objects) if pieces else None
        return shape.key() if shape else ActionKey(text=phrase)


def _table(sections: Mapping[str, Iterable[str]], name: str, norm: "_Norm") -> dict[str, str]:
    out: dict[str, str] = {}
    for target, phrases in sections.items():
        for phrase in phrases:
            if out.setdefault(norm(phrase), target) != target:
                raise LexiconError(f"{name}: {phrase!r} means two things")
    return out


class _Norm:
    def __init__(self, determiners: frozenset[str], lemmas: Mapping[str, str]) -> None:
        self.determiners, self.lemmas = determiners, lemmas

    def __call__(self, text: str) -> str:
        return normalize(text, self.determiners, self.lemmas)


def parse_lexicon(core: Mapping[str, Any], vocabulary: Mapping[str, Any]) -> Lexicon:
    """Merge the core grammar with one policy set's vocabulary (both already YAML-decoded)."""
    unknown = vocabulary.keys() - _VOCABULARY_SECTIONS
    if unknown:  # a lemma or a determiner could rewrite "may not" itself: grammar stays core
        raise LexiconError(f"the vocabulary redefines core sections {sorted(unknown)}")
    drop = frozenset(core["determiners"])
    lemmas = dict(core["lemmas"])
    norm = _Norm(drop, lemmas)
    tables = {section: _table(core[section], section, norm) for section in _CORE_TABLES}
    tables["calendars"] = _table(vocabulary.get("calendars", {}), "calendars", norm)
    lexicon = Lexicon(
        raw={**core, **vocabulary},
        determiners=drop,
        lemmas=lemmas,
        numbers=core["numbers"],
        tables=tables,
        verbs=frozenset(norm(v) for v in vocabulary.get("verbs", [])),
        objects=frozenset(norm(o) for o in vocabulary.get("objects", [])),
        actions={},
        call_verbs=frozenset(norm(v) for v in core["call_verbs"]),
        requester_exclusion=tuple(norm(p) for p in core["requester_exclusion"]),
        session_binding=tuple(norm(p) for p in core["session_binding"]),
        vague=tuple(Vague(v["slot"], v["question"], tuple(v["phrases"])) for v in core["vague"]),
        shape_hints=tuple(
            Vague("sentence", h["question"], tuple(h["phrases"])) for h in core["shape_hints"]
        ),
    )
    actions: dict[ActionKey, str] = {}
    for target, phrases in vocabulary.get("actions", {}).items():
        for phrase in phrases:
            key = lexicon.action_key(norm(phrase))
            if actions.setdefault(key, target) != target:
                raise LexiconError(f"actions: {phrase!r} means two things")
    return replace(lexicon, actions=actions)


def _yaml(path: Path | None) -> Mapping[str, Any]:
    return {} if path is None else yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_lexicon(path: Path = LEXICON_PATH, vocabulary: Path | None = None) -> Lexicon:
    """The core lexicon at ``path``, plus the policy set's ``vocabulary`` file if given."""
    return parse_lexicon(_yaml(path), _yaml(vocabulary))


def check_lexicon(lexicon: Lexicon, catalog: Catalog, inventory: Inventory) -> None:
    tiers = {env.tier for env in inventory.environments}
    actions = (catalog.groups.keys() | catalog.tools.keys()) - {GRANT_GROUP}
    evidence = set(get_args(EvidenceRule.model_fields["evidence"].annotation))
    targets = (
        ("actions", actions, lexicon.actions.values()),
        ("tiers", tiers | set(get_args(Tier)), lexicon.tables["tiers"].values()),
        ("evidence", evidence, lexicon.tables["evidence"].values()),
    )
    bad = [f"{section} -> {t!r}" for section, known, ts in targets for t in ts if t not in known]
    if bad:
        raise LexiconError(f"lexicon points at unknown names: {sorted(set(bad))}")


LEXICON = load_lexicon()  # the core alone: no actions or calendars of any policy set
