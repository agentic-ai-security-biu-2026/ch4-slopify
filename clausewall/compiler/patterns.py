"""Offline English → IR parser: a small grammar over a controlled vocabulary. No LLM, no guessing.

A clause is normalized (lowercase words and commas, determiners dropped, lemmas applied; see
``lexicon.yaml``) and then matched against exactly one rule shape, picked by its marker:

    window     "during <calendar>, no <who> may <action> on <tiers>"   (or "during" at the end)
    approval   "<action> on <tiers> requires approval from <approvers>, ..., within the last <age>"
    elevation  "<who> may <action> on <tiers> only with an elevation ... <age> ... <session>"
    evidence   "no <who> may <action> [on <tiers>] unless <evidence>"
    expiry     "elevations ... expire after <age>": always refused, it never says what is guarded

Each shape cuts the sentence into slot phrases, and each phrase must be consumed completely by the
lexicon or a slot pattern. Anything vague, unknown, missing or left over becomes a question in a
``Refusal``; a filled rule must also pass ``validate_rule`` with no problems.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

import yaml

from clausewall.catalog import GRANT_GROUP, Catalog, Inventory
from clausewall.compiler.ambiguity import SHAPES, QuestionList, Refusal, Vague, vague_hits
from clausewall.compiler.clauses import Clause
from clausewall.compiler.ir import RULE, AnyRule, Calendar, EvidenceRule, Source
from clausewall.compiler.validate import validate_rule

LEXICON_PATH = Path(__file__).with_name("lexicon.yaml")

_TOKEN = re.compile(r"[a-z0-9]+(?:[_-][a-z0-9]+)*|,")
_QUANTIFIERS = frozenset({"any", "all", "every"})
_DISTINCT = frozenset({"different", "distinct", "separate"})
_SCOPE_NOUNS = "environment|database|service|configuration|config"
_AGE = r"(?:given )?(?:within last|in last|less than|no older than|expire after) "
_AGE += r"(?P<num>\S+) (?P<unit>\S+)(?: ago| old)?"
_MARKERS = {
    "window": r"(?:^| )during ",
    "approval": r" (?:require|need) approval(?: |$)",
    "elevation": r" only with ",
    "evidence": r" unless ",
    "expiry": r" expire after ",
}
_CORES = (  # (pattern, is a prohibition); the first match wins
    (re.compile(r"no (?P<who>.+?) may (?P<act>.+)"), True),
    (re.compile(r"(?P<who>.+?) (?:may|must|shall) not (?P<act>.+)"), True),
    (re.compile(r"(?P<who>.+?) cannot (?P<act>.+)"), True),
    (re.compile(r"(?P<who>.+?) may (?P<act>.+)"), False),
)
_PASSIVE = re.compile(r"no (?P<obj>.+?) may be (?P<verb>\S+)(?P<rest>.*)")
EFFECTS = {
    "window": "deny",
    "approval": "require_approval",
    "elevation": "deny",
    "evidence": "deny",
}
REQUIRED = {
    "window": ("principal", "actions", "resource", "calendar"),
    "approval": ("principal", "actions", "resource", "approvers", "max_age"),
    "elevation": ("principal", "actions", "resource", "max_age", "session_bound"),
    "evidence": ("principal", "actions", "resource", "evidence"),
}

Slots = dict[str, object]


class LexiconError(ValueError):
    """The lexicon is malformed or points at names the catalog or inventory does not have."""


def normalize(text: str, determiners: frozenset[str], lemmas: Mapping[str, str]) -> str:
    words = _TOKEN.findall(text.lower())
    return " ".join(lemmas.get(w, w) for w in words if w not in determiners)


@dataclass(frozen=True)
class Lexicon:
    raw: Mapping[str, Any]  # the YAML as written (untyped), for hints
    determiners: frozenset[str]
    lemmas: Mapping[str, str]
    numbers: Mapping[str, int]
    tables: Mapping[str, Mapping[str, str]]  # section -> normalized phrase -> target
    requester_exclusion: tuple[str, ...]
    session_binding: tuple[str, ...]
    vague: tuple[Vague, ...]

    def norm(self, text: str) -> str:
        return normalize(text, self.determiners, self.lemmas)


def load_lexicon(path: Path = LEXICON_PATH) -> Lexicon:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    drop, lemmas = frozenset(data["determiners"]), data["lemmas"]

    def table(section: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for target, phrases in data[section].items():
            for phrase in phrases:
                if out.setdefault(normalize(phrase, drop, lemmas), target) != target:
                    raise LexiconError(f"{section}: {phrase!r} means two things")
        return out

    sections = ("units", "principals", "roles", "tiers", "calendars", "actions", "evidence")
    return Lexicon(
        raw=data,
        determiners=drop,
        lemmas=lemmas,
        numbers=data["numbers"],
        tables={section: table(section) for section in sections},
        requester_exclusion=tuple(normalize(p, drop, lemmas) for p in data["requester_exclusion"]),
        session_binding=tuple(normalize(p, drop, lemmas) for p in data["session_binding"]),
        vague=tuple(Vague(v["slot"], v["question"], tuple(v["phrases"])) for v in data["vague"]),
    )


def check_lexicon(lexicon: Lexicon, catalog: Catalog, inventory: Inventory) -> None:
    tiers = {env.tier for env in inventory.environments}
    actions = (catalog.groups.keys() | catalog.tools.keys()) - {GRANT_GROUP}
    evidence = set(get_args(EvidenceRule.model_fields["evidence"].annotation))
    bad = [
        f"{section} -> {target!r}"
        for section, known in (("actions", actions), ("tiers", tiers), ("evidence", evidence))
        for target in lexicon.tables[section].values()
        if target not in known
    ]
    if bad:
        raise LexiconError(f"lexicon points at unknown names: {sorted(set(bad))}")


LEXICON = load_lexicon()


def _take(pattern: str, tail: str) -> tuple[re.Match[str] | None, str]:
    """Cut the first match of ``pattern`` out of ``tail``."""
    match = re.search(pattern, tail)
    if match is None:
        return None, tail
    return match, f"{tail[: match.start()]} {tail[match.end() :]}"


def _alternation(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


class _Parser:
    def __init__(self, lexicon: Lexicon, catalog: Catalog, questions: QuestionList) -> None:
        self.lex, self.catalog, self.q = lexicon, catalog, questions
        self.table = lexicon.tables
        self.literal = {g.lower(): g for g in catalog.groups if g != GRANT_GROUP}
        self.literal |= {tool: tool for tool in catalog.tools}
        tier = rf"\b(?:{_alternation(self.table['tiers'])})\b"
        self.tier = tier
        tiers = rf"(?P<tiers>{tier}(?:(?: ,)?(?: or| and)? {tier})*)"
        self.scopes = (  # prepositional before adjectival, so a tier is never read twice
            rf"(?:^| )(?:on|to|in|against) {tiers}(?: environment| tier)?(?= |$)",
            r"(?:^| )(?:on|to|in|against) (?:any|every|all) (?:environment|tier)(?= |$)"
            r"|(?:^| )anywhere(?= |$)",
            rf"(?:^| ){tiers}(?= (?:{_SCOPE_NOUNS}))",
        )

    # ---- shapes ----

    def parse(self, text: str) -> tuple[str | None, Slots]:
        found = [kind for kind, marker in _MARKERS.items() if re.search(marker, text)]
        if not found:
            self.q.ask("sentence", "No supported rule shape matches this sentence.")
            return None, {}
        if len(found) > 1:
            self.q.ask(
                "sentence",
                f"This sentence mixes the {' and '.join(found)} shapes, but "
                "one bullet compiles to one rule. Split it into separate bullets.",
            )
            return None, {}
        kind = found[0]
        slots = getattr(self, f"_{kind}")(text)
        return ("elevation" if kind == "expiry" else kind), slots

    def _window(self, text: str) -> Slots:
        match = re.fullmatch(r"during (?P<cal>.+?) , (?P<core>.+)", text) or re.fullmatch(
            r"(?P<core>.+?) during (?P<cal>.+)", text
        )
        if match is None:
            self.q.ask("sentence", "Write the window as 'During <calendar>, no <who> may ...'.")
            return {}
        cal = self._lookup("calendar", "calendars", match["cal"], "a calendar the gateway has")
        return {**self._prohibition(match["core"], "during"), **cal}

    def _evidence(self, text: str) -> Slots:
        core, evidence = text.split(" unless ", 1)
        ev = self._lookup("evidence", "evidence", evidence, "evidence the gateway records")
        return {**self._prohibition(core, "unless"), **ev}

    def _approval(self, text: str) -> Slots:
        match = re.fullmatch(r"(?P<subject>.+?) (?:require|need) approval(?P<tail>.*)", text)
        assert match is not None  # the marker guarantees it
        slots: Slots = {"principal": "anyone", **self._action_scope(match["subject"])}
        tail = match["tail"]
        who, tail = _take(
            r"\bfrom (?P<who>.+?)(?= ,| given | within | in last | less than |$)", tail
        )
        exclusion, tail = _take(rf"\b(?:{_alternation(self.lex.requester_exclusion)})\b", tail)
        if who is not None:
            slots |= self._approvers(who["who"], exclusion is not None)
        slots |= self._age(tail)
        tail = re.sub(_AGE, " ", tail, count=1)
        self._leftover(tail, "after 'approval'")
        return slots

    def _elevation(self, text: str) -> Slots:
        core, tail = text.split(" only with ", 1)
        slots = self._core(core)
        if slots.pop("negative", True):
            self.q.ask(
                "sentence",
                "'only with' needs a permission: 'An agent may <action> on "
                "<tiers> only with an elevation ...'.",
            )
        head, tail = _take(r"^elevation\b", tail)
        if head is None:
            self.q.ask(
                "sentence", "Only 'only with an elevation ...' is supported after 'only with'."
            )
            return slots
        _, tail = _take(r"\bgranted(?: to (?:it|agent|them))?\b", tail)
        return slots | self._elevation_tail(tail)

    def _expiry(self, text: str) -> Slots:
        subject, tail = text.split(" expire after ", 1)
        match = re.fullmatch(
            r"(?:elevated permission|elevation)(?: granted to (?P<who>.+))?", subject
        )
        if match is None:
            self.q.ask(
                "sentence", "Only elevations can expire; this sentence does not say what expires."
            )
            return {}
        self.q.ask(
            "actions",
            "Which actions require a fresh elevation? The sentence says when an "
            "elevation expires, not what it is needed for. Reword it as: "
            + SHAPES[2].split(": ", 1)[1],
        )
        who = match["who"]
        slots = self._lookup("principal", "principals", who, "a principal") if who else {}
        return slots | self._elevation_tail(f"expire after {tail}")

    # ---- slot phrases ----

    def _prohibition(self, core: str, marker: str) -> Slots:
        slots = self._core(core)
        if not slots.pop("negative", False):
            self.q.ask(
                "sentence",
                f"'{marker}' needs a prohibition such as 'no agent may ...'; '{core}' is not one.",
            )
        return slots

    def _core(self, core: str) -> Slots:
        passive = _PASSIVE.fullmatch(core)
        if passive and passive["obj"] not in self.table["principals"]:
            act = f"{passive['verb']} {passive['obj']}{passive['rest']}"
            return {"negative": True, "principal": "anyone", **self._action_scope(act)}
        for pattern, negative in _CORES:
            if match := pattern.fullmatch(core):
                who = self._lookup("principal", "principals", match["who"], "a principal")
                return {"negative": negative, **who, **self._action_scope(match["act"])}
        self.q.ask("sentence", f"Could not find '<who> may ...' or 'no <who> may ...' in '{core}'.")
        return {}

    def _lookup(self, slot: str, section: str, phrase: str, what: str) -> Slots:
        value = self.table[section].get(phrase)
        if value is None:
            self.q.ask(slot, f"'{phrase}' is not {what} I know. Which one is meant?")
            return {}
        return {slot: value}

    def _action_scope(self, phrase: str) -> Slots:
        phrase, resource = self._scope(phrase)
        actions = self._actions(phrase)
        slots: Slots = {}
        if actions:
            slots["actions"] = actions
            if resource is None and not self._targets_environment(actions):
                resource = "any"  # nothing to scope: these tools never take an environment
        if resource is not None:
            slots["resource"] = resource
        return slots

    def _scope(self, phrase: str) -> tuple[str, object]:
        found: list[re.Match[str]] = []
        for pattern in self.scopes:
            found += re.finditer(pattern, phrase)
            phrase = re.sub(pattern, " ", phrase)
        phrase = " ".join(phrase.split())
        if len(found) > 1:
            named = ", ".join(repr(m.group().strip()) for m in found)
            self.q.ask(
                "resource",
                f"The environments are named more than once ({named}). "
                "Name them once, e.g. 'on production or staging'.",
            )
            return phrase, None
        if not found:
            unknown = re.search(r"(?:^| )(?:on|to|in) (\S+) environment(?= |$)", phrase)
            if unknown:
                self.q.ask("resource", f"'{unknown[1]}' is not an environment tier I know.")
            return phrase, None
        tiers = found[0].groupdict().get("tiers")
        if not tiers:
            return phrase, "any"
        names = [self.table["tiers"][t] for t in re.findall(self.tier, tiers)]
        return phrase, {"tiers": list(dict.fromkeys(names))}

    def _actions(self, phrase: str) -> list[str] | None:
        phrase = " ".join(w for w in phrase.split() if w not in _QUANTIFIERS)
        if not phrase:
            return None
        pieces = [phrase] if self._action(phrase) else re.split(r" (?:, or|,|or) ", phrase)
        unknown = [piece for piece in pieces if not self._action(piece)]
        if unknown:
            quoted = ", ".join(f"'{piece}'" for piece in unknown)
            self.q.ask(
                "actions", f"{quoted} is not an action I know. Which action group or tool is meant?"
            )
            return None
        return list(dict.fromkeys(self._action(piece) for piece in pieces))

    def _action(self, piece: str) -> str | None:
        return self.table["actions"].get(piece) or self.literal.get(piece)

    def _targets_environment(self, actions: list[str]) -> bool:
        return any(
            tool.resource_arg
            for name, tool in self.catalog.tools.items()
            for action in actions
            if name == action or action in self.catalog.group_closure(tool.group)
        )

    def _approvers(self, phrase: str, excludes_requester: bool) -> Slots:
        count, distinct, role, unknown = None, False, None, []
        for word in phrase.split():
            if word.isdigit() or word in self.lex.numbers:
                count = int(word) if word.isdigit() else self.lex.numbers[word]
            elif word in _DISTINCT:
                distinct = True
            elif word in self.table["roles"]:
                role = self.table["roles"][word]
            else:
                unknown.append(word)
        if unknown:
            self.q.ask("approvers", f"'{' '.join(unknown)}' in 'from {phrase}' is not understood.")
        if count is None:
            self.q.ask("approvers.count")
        if role is None:
            self.q.ask(
                "approvers.role", f"'{phrase}' names no role I know. Which role must approve?"
            )
        if count is not None and count > 1 and not distinct:
            self.q.ask("approvers.distinct", count=count)
        if not excludes_requester:
            self.q.ask("approvers.exclude_requester")
        if count is None or role is None or unknown:
            return {}
        distinct = distinct or count == 1  # a single approver is trivially distinct
        approvers = {"count": count, "role": role, "distinct": distinct, "exclude_requester": True}
        return {"approvers": approvers} if excludes_requester else {}

    def _age(self, tail: str) -> Slots:
        match = re.search(_AGE, tail)
        if match is None:
            return {}
        value, unit = match["num"], self.table["units"].get(match["unit"])
        number = int(value) if value.isdigit() else self.lex.numbers.get(value)
        if number is None or unit is None:
            self.q.ask(
                "max_age",
                f"'{value} {match['unit']}' is not a duration I can read. "
                "Give a number and a unit (seconds, minutes or hours).",
            )
            return {}
        return {"max_age": {"value": number, "unit": unit}}

    def _elevation_tail(self, tail: str) -> Slots:
        slots = self._age(tail)
        tail = re.sub(_AGE, " ", tail, count=1)
        session, tail = _take(rf"\b(?:{_alternation(self.lex.session_binding)})\b", tail)
        if session is not None:
            slots["session_bound"] = True
        self._leftover(tail, "about the elevation")
        return slots

    def _leftover(self, tail: str, where: str) -> None:
        rest = " ".join(w for w in tail.split() if w != ",")
        if rest:
            self.q.ask(
                "sentence",
                f"The words '{rest}' {where} were not understood, and dropping "
                "them could change the rule. Remove or reword them.",
            )


def _hints(lex: Lexicon, catalog: Catalog, inventory: Inventory) -> dict[str, tuple[str, ...]]:
    raw = lex.raw
    actions = (*sorted(g for g in catalog.groups if g != GRANT_GROUP), *sorted(catalog.tools))
    tiers = (*sorted({env.tier for env in inventory.environments}), "any environment")
    return {
        "principal": ("agent", "engineer", "no one"),
        "actions": actions,
        "resource": tiers,
        "resource.tiers": tiers,
        "calendar": tuple(p for ps in raw["calendars"].values() for p in ps),
        "approvers": ("from <N> different engineers, neither of whom is the requester",),
        "approvers.role": tuple(raw["roles"]),
        "approvers.distinct": ("different engineers",),
        "approvers.exclude_requester": tuple(raw["requester_exclusion"]),
        "max_age": ("seconds", "minutes", "hours"),
        "session_bound": ("in its current session",),
        "evidence": tuple(p for ps in raw["evidence"].values() for p in ps),
        "sentence": SHAPES,
    }


def parse_clause(
    clause: Clause,
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    *,
    lexicon: Lexicon = LEXICON,
) -> AnyRule | Refusal:
    """The clause as a fully filled, validated rule, or a refusal with clarifying questions."""
    check_lexicon(lexicon, catalog, inventory)
    questions = QuestionList(_hints(lexicon, catalog, inventory))
    hidden = sorted({c for c in clause.text if c.isalnum() and not c.isascii()})
    if hidden:  # the tokenizer would drop them silently (full-width "or staging")
        questions.ask(
            "sentence",
            f"The letters {''.join(hidden)!r} are not plain ASCII, and the parser would skip "
            "them without a word. Write the clause in plain ASCII letters and digits.",
        )
    for slot, question in vague_hits(clause.text, lexicon.vague):
        questions.ask(slot, question)
    kind, slots = _Parser(lexicon, catalog, questions).parse(lexicon.norm(clause.text))
    for slot in REQUIRED.get(kind or "", ()):
        if slot not in slots:
            questions.ask(slot)
    source = Source(file=clause.file, line=clause.line, sha256=clause.sha256)
    if questions.questions or kind is None:
        return Refusal(clause.id, source, clause.text, questions.questions)
    rule = RULE.validate_python(
        {
            **slots,
            "kind": kind,
            "effect": EFFECTS[kind],
            "clause_id": clause.id,
            "source": source,
            "parsed_by": "patterns",
            "signoff": {"status": "pending", "back_translation": None},
            "assumed": [],
        }
    )
    for problem in validate_rule(rule, catalog, inventory, calendars):
        questions.ask_problem(problem)
    return (
        Refusal(clause.id, source, clause.text, questions.questions)
        if questions.questions
        else rule
    )
