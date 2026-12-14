"""Slot phrases: the pieces a rule shape cuts a sentence into, each consumed completely.

A ``SlotReader`` turns one phrase into slot values (actions, scope, approvers, an age, ...) or
asks a question about it. Nothing is skipped: a word that no table or pattern accounts for is
named in a question, never dropped.

Actions are read compositionally (see ``lexicon.py``). A coordinated phrase can have up to three
readings: the whole phrase as one vocabulary entry; verbs times objects, pair by pair ("delete
or drop a database" = delete database, drop database); and piece by piece ("deploy or drop a
database" = deploy, drop database). An entry for the whole phrase wins, since its author defined
exactly that coordination. Otherwise the readings that resolve completely must agree, else the
parser asks which one is meant.
"""

import re
from collections.abc import Iterable

from clausewall.catalog import GRANT_GROUP, Catalog
from clausewall.compiler.ambiguity import QuestionList
from clausewall.compiler.lexicon import ActionKey, Lexicon, conjuncts, verb_object_shape

Slots = dict[str, object]
ASSUMED = "assumed"  # the slot names a phrase filled with a default, not with its own words

QUANTIFIERS = frozenset({"any", "all", "every"})
_DISTINCT = frozenset({"different", "distinct", "separate"})
# "within 30 minutes" is read as "within the last 30 minutes": the read-back says which it is
AGE = r"(?:given )?(?:within(?: last)?|in last|less than|no older than|expire after) "
AGE += r"(?P<num>\S+) (?P<unit>\S+)(?: ago| old)?"
# "delete any environment", "recreate all environments": the object itself is every tier
_EVERY_ENVIRONMENT = re.compile(r"(?:^| )(?:any|every|all) environment(?= |$)")
_FROM = r"\bfrom (?P<who>.+?)(?= ,| given | within | in last | less than |$)"


def take(pattern: str, tail: str) -> tuple[re.Match[str] | None, str]:
    """Cut the first match of ``pattern`` out of ``tail``."""
    match = re.search(pattern, tail)
    if match is None:
        return None, tail
    return match, f"{tail[: match.start()]} {tail[match.end() :]}"


def alternation(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


def _quoted(items: Iterable[str]) -> str:
    return ", ".join(f"'{item}'" for item in items)


class SlotReader:
    def __init__(
        self,
        lexicon: Lexicon,
        catalog: Catalog,
        questions: QuestionList,
        all_tiers: tuple[str, ...] = (),
    ) -> None:
        """``all_tiers``: the inventory's tiers, for "delete any environment" (all of them)."""
        self.lex, self.catalog, self.q = lexicon, catalog, questions
        self.all_tiers = all_tiers
        self.table = lexicon.tables
        self.literal = {g.lower(): g for g in catalog.groups if g != GRANT_GROUP}
        self.literal |= {tool: tool for tool in catalog.tools}
        self.tier = rf"\b(?:{alternation(self.table['tiers'])})\b"
        tiers = rf"(?P<tiers>{self.tier}(?:(?: ,)?(?: or| and)? {self.tier})*)"
        nouns = alternation({"environment", *lexicon.objects})
        self.scopes = (  # prepositional before adjectival, so a tier is never read twice
            rf"(?:^| )(?:on|to|in|against) {tiers}(?: environment| tier)?(?= |$)",
            r"(?:^| )(?:on|to|in|against) (?:any|every|all) (?:environment|tier)(?= |$)"
            r"|(?:^| )anywhere(?= |$)",
            rf"(?:^| ){tiers}(?= (?:{nouns})\b)",
        )

    # ---- lookups ----

    def lookup(self, slot: str, section: str, phrase: str, what: str) -> Slots:
        value = self.table[section].get(phrase)
        if value is None:
            self.q.ask(slot, f"'{phrase}' is not {what} I know. Which one is meant?")
            return {}
        return {slot: value}

    def leftover(self, tail: str, where: str) -> None:
        rest = " ".join(w for w in tail.split() if w != ",")
        if rest:
            self.q.ask(
                "sentence",
                f"The words '{rest}' {where} were not understood, and dropping "
                "them could change the rule. Remove or reword them.",
            )

    # ---- actions and scope ----

    def action_scope(self, phrase: str) -> Slots:
        phrase, resource = self.scope(phrase)
        if resource is None and self.all_tiers and _EVERY_ENVIRONMENT.search(phrase):
            resource = {"tiers": list(self.all_tiers)}  # the object names every environment
        actions = self.actions(phrase)
        slots: Slots = {}
        if actions:
            slots["actions"] = actions
        if resource is None and not self._targets_environment(
            actions or list(self.literal.values())
        ):
            resource = "any"  # nothing to scope: these tools never take an environment
        if resource is not None:
            slots["resource"] = resource
        return slots

    def scope(self, phrase: str) -> tuple[str, object]:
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

    def actions(self, phrase: str) -> list[str] | None:
        phrase = " ".join(w for w in phrase.split() if w not in QUANTIFIERS)
        if not phrase:
            return None
        pieces = conjuncts(phrase)
        whole = self.action(phrase)
        if whole is not None or pieces is None:
            if whole is None:
                self._unknown([phrase])
            return None if whole is None else [whole]
        readings: list[list[str]] = []
        unknown: list[str] = []
        shape = verb_object_shape(pieces, self.lex.verbs, self.lex.objects)
        if shape and len(shape.verbs) * max(len(shape.objects), 1) > 1:
            pairs = [f"{v} {o}".strip() for v in shape.verbs for o in shape.objects or ("",)]
            unknown = [pair for pair in pairs if self.action(pair) is None]
            if not unknown:
                readings.append([a for p in pairs if (a := self.action(p))])
        if len(pieces) > 1:
            missing = [piece for piece in pieces if self.action(piece) is None]
            if not missing:
                readings.append([a for p in pieces if (a := self.action(p))])
            unknown = unknown or missing
        distinct = list({frozenset(r): list(dict.fromkeys(r)) for r in readings}.values())
        if len(distinct) > 1:
            options = " or as ".join(", ".join(r) for r in distinct)
            self.q.ask("actions", f"'{phrase}' can be read as {options}. Which is meant?")
            return None
        if not distinct:
            self._unknown(unknown or [phrase])
            return None
        return distinct[0]

    def action(self, piece: str) -> str | None:
        """One action phrase: a vocabulary entry, a literal name, or 'call <literal>'."""
        key = self.lex.action_key(piece)
        found = self.lex.actions.get(key) or self.lex.actions.get(ActionKey(text=piece))
        if found is not None:
            return found
        verb, _, rest = piece.partition(" ")
        if verb in self.lex.call_verbs and rest in self.literal:
            return self.literal[rest]
        return self.literal.get(piece)

    def _unknown(self, pieces: list[str]) -> None:
        self.q.ask(
            "actions",
            f"{_quoted(pieces)} is not an action I know. Which action group or tool is meant?",
        )

    def _targets_environment(self, actions: list[str]) -> bool:
        return any(
            tool.resource_arg
            for name, tool in self.catalog.tools.items()
            for action in actions
            if name == action or action in self.catalog.group_closure(tool.group)
        )

    # ---- conditions ----

    def approval_tail(self, tail: str) -> Slots:
        """Everything after the word 'approval': approvers, requester exclusion, age."""
        exclusion, tail = take(rf"\b(?:{alternation(self.lex.requester_exclusion)})\b", tail)
        who, tail = take(_FROM, tail)
        slots = self.approvers(who["who"], exclusion is not None) if who is not None else {}
        slots |= self.age(tail)
        self.leftover(re.sub(AGE, " ", tail, count=1), "after 'approval'")
        return slots

    def approvers(self, phrase: str, excludes_requester: bool) -> Slots:
        """The approvers: a number and a role must be written; the rest may be a default.

        The gateway counts each approver once and never counts the requester, so a rule that
        omits "different" or "neither of whom is the requester" can only mean those; the parser
        fills them in and records ``approvers`` in ``ASSUMED`` so the read-back says so. A number
        or a role is never filled in: those are asked.
        """
        count, distinct, role, unknown = None, False, None, []
        for word in phrase.split():
            if word.isdigit() or word in self.lex.numbers:
                count = int(word) if word.isdigit() else self.lex.numbers[word]
            elif word in _DISTINCT:
                distinct = True
            elif word in self.table["roles"]:
                role = self.table["roles"][word]
            elif word != ",":
                unknown.append(word)
        if unknown:
            said = " ".join(phrase.split())
            self.q.ask("approvers", f"'{' '.join(unknown)}' in 'from {said}' is not understood.")
        if count is None:
            self.q.ask("approvers.count")
        if role is None:
            self.q.ask(
                "approvers.role", f"'{phrase}' names no role I know. Which role must approve?"
            )
        if count is None or role is None or unknown:
            return {}
        defaulted = (count > 1 and not distinct) or not excludes_requester
        approvers = {"count": count, "role": role, "distinct": True, "exclude_requester": True}
        return {"approvers": approvers, ASSUMED: ["approvers"] if defaulted else []}

    def age(self, tail: str) -> Slots:
        match = re.search(AGE, tail)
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

    def elevation_tail(self, tail: str) -> Slots:
        slots = self.age(tail)
        tail = re.sub(AGE, " ", tail, count=1)
        session, tail = take(rf"\b(?:{alternation(self.lex.session_binding)})\b", tail)
        if session is not None:
            slots["session_bound"] = True
        self.leftover(tail, "about the elevation")
        return slots
