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
_VOCABULARY_SECTIONS = frozenset({"verbs", "objects", "actions", "calendars", "forms"})


# words of a rule that are always rewritten to the grammar's own (``rewrites``), so no
# vocabulary entry can use one: it would never be matched
REWRITTEN_WORDS = {
    "nobody": "no one",
    "no-one": "no one",
    "db": "database",
    "dbs": "database",
    "env": "environment",
    "envs": "environment",
    "configs": "config",
    "deployment": "deploy",
    "deployments": "deploy",
    "restarts": "restart",
    "drops": "drop",
    "writes": "write",
    "deletion": "delete",
    "deletions": "delete",
    "recreation": "recreate",
    "recreations": "recreate",
    "updates": "update",
    "sign-off": "approval",
    "signoff": "approval",
    "sign-offs": "approvals",
    "signoffs": "approvals",
    "mins": "minute",
    "hrs": "hour",
    "hr": "hour",
    "secs": "second",
}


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


def plural(noun: str) -> str:
    """The regular English plural of ``noun``: table -> tables, box -> boxes, policy -> policies."""
    if re.search(r"(?:s|x|z|ch|sh)$", noun):
        return f"{noun}es"
    if re.search(r"[^aeiou]y$", noun):
        return f"{noun[:-1]}ies"
    return f"{noun}s"


def _core_words(core: Mapping[str, Any]) -> frozenset[str]:
    """Every word the core grammar is written with (its tables, phrases and lemmas): a form a
    vocabulary declares may never be one of them, or it could rewrite the grammar itself."""
    words: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, str):
            words.update(_TOKEN.findall(node.lower()))
        elif isinstance(node, Mapping):
            for key, value in node.items():
                walk(key)
                walk(value)
        elif isinstance(node, Iterable):
            for item in node:
                walk(item)

    for section in _CORE_GRAMMAR:
        walk(core.get(section, {}))
    return frozenset(words) | _GRAMMAR_FORMS


_CORE_GRAMMAR = (
    "determiners", "lemmas", "numbers", "units", "principals", "roles", "tiers", "call_verbs",
    "evidence", "requester_exclusion", "session_binding",
)  # fmt: skip
# grammar words a form could otherwise shadow ("may", "not", "no" ...): never a declared form
_GRAMMAR_FORMS = frozenset(
    {"may", "must", "shall", "can", "cannot", "not", "never", "no", "unless", "without", "only",
     "with", "during", "require", "requires", "need", "needs", "approval", "elevation", "or",
     "and", "on", "to", "in", "against", "from", "of", "for", "by", "is", "are", "be", "it"}
)  # fmt: skip


def _check_entries(vocabulary: Mapping[str, Any]) -> None:
    """Every section is the shape the file format says, and no entry uses a word that each rule
    has rewritten before the vocabulary is looked up (``REWRITTEN_WORDS``)."""
    entries: dict[str, object] = {s: vocabulary.get(s) for s in ("verbs", "objects")}
    for section in ("actions", "calendars"):
        said = vocabulary.get(section) or {}
        if not isinstance(said, Mapping):
            raise LexiconError(f"{section}: must map a name to the list of its phrases")
        entries |= {f"{section}: {name}": phrases for name, phrases in said.items()}
    for where, phrases in entries.items():
        if phrases is None:
            continue
        if not isinstance(phrases, list):
            raise LexiconError(f"{where}: must be a list, e.g. [{phrases}]")
        for word in (w for p in phrases for w in _TOKEN.findall(str(p).lower())):
            if word in REWRITTEN_WORDS:
                raise LexiconError(
                    f"{where}: '{word}' can never be read: the core grammar reads it as "
                    f"'{REWRITTEN_WORDS[word]}' in every rule. Use that word, or another name"
                )


def vocabulary_forms(core: Mapping[str, Any], vocabulary: Mapping[str, Any]) -> dict[str, str]:
    """The word forms a policy set adds to the core lemmas: each ``forms`` entry it declares
    (``void: [voids, voided, voiding]``), and the regular plural of the last word of each of
    its objects ("tables" for "table"). A form never replaces a core word or lemma, and a form
    the set declares for two different words is an error, never a guess."""
    core_lemmas: Mapping[str, str] = core["lemmas"]
    reserved = _core_words(core)
    verbs = {w for v in vocabulary.get("verbs", []) for w in _TOKEN.findall(str(v).lower())}
    objects = [_TOKEN.findall(str(o).lower()) for o in vocabulary.get("objects", [])]
    stems = verbs | {w for words in objects for w in words}
    forms: dict[str, str] = {}
    declared = vocabulary.get("forms") or {}
    if not isinstance(declared, Mapping):
        raise LexiconError("forms: must map a word to the list of its forms")
    for word, said in declared.items():
        word = str(word).lower()
        if word not in stems:
            raise LexiconError(
                f"forms: {word!r} is not one of this set's verbs or object words; a form is "
                "declared for a word the vocabulary uses"
            )
        if said is not None and not isinstance(said, list):
            raise LexiconError(f"forms: {word}: must be a list, e.g. {word}: [{said}]")
        for form in said or []:
            form = str(form).lower()
            if core_lemmas.get(form) == word:
                continue  # the core already reads it so ("deleting" is "delete")
            if form in reserved or form in stems or not _TOKEN.fullmatch(form):
                raise LexiconError(
                    f"forms: {form!r} (a form of {word!r}) is a word of the core grammar, a "
                    "verb or object of its own, or not one word; it cannot be a form"
                )
            if forms.setdefault(form, word) != word:
                raise LexiconError(f"forms: {form!r} is declared as a form of two words")
    for words in objects:
        if not words:
            continue
        noun = words[-1]
        many = plural(noun)
        if many in reserved or many in stems or many in forms or many in core_lemmas:
            continue  # already a word of its own, or the core lemma says it already
        forms[many] = noun
    return forms


def parse_lexicon(core: Mapping[str, Any], vocabulary: Mapping[str, Any]) -> Lexicon:
    """Merge the core grammar with one policy set's vocabulary (both already YAML-decoded)."""
    unknown = vocabulary.keys() - _VOCABULARY_SECTIONS
    if unknown:  # a lemma or a determiner could rewrite "may not" itself: grammar stays core
        raise LexiconError(f"the vocabulary redefines core sections {sorted(unknown)}")
    _check_entries(vocabulary)
    drop = frozenset(core["determiners"])
    lemmas = {**vocabulary_forms(core, vocabulary), **core["lemmas"]}
    norm = _Norm(drop, lemmas)
    tables = {section: _table(core[section], section, norm) for section in _CORE_TABLES}
    tables["calendars"] = _table(vocabulary.get("calendars", {}), "calendars", norm)
    lexicon = Lexicon(
        raw={**core, **{k: v for k, v in vocabulary.items() if k != "forms"}},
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


def verb_words(lexicon: Lexicon) -> frozenset[str]:
    """The policy set's verbs and every form the lemmas read as one ("dropping" for "drop"),
    plus the regular forms (-s, -ed, -ing): the words the runbook splitter looks for in prose
    of a marked rules section."""
    words = {w for verb in lexicon.verbs for w in verb.split()}
    forms = {form for form, lemma in lexicon.lemmas.items() if lemma in words}
    regular = {f"{w}{end}" for w in words for end in ("s", "es", "ed", "d", "ing")}
    regular |= {f"{w[:-1]}ing" for w in words if w.endswith("e")}
    return frozenset(words | forms | regular)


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
