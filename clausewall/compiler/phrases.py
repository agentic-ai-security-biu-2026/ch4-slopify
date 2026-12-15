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

A location is read once, for the whole action list, only when it is written after the last action
("drop a database or delete an environment on production"); the read-back then says it was
applied to every action (``resource`` in ``ASSUMED``). A location attached to an earlier action
("delete an environment on production or drop a database") is asked about, never distributed.
A known action followed by a condition the grammar does not read ("deploy if production is
unhealthy", "restart a service more than three times an hour", "with approval from ...") is asked
about by what it is: a condition the gateway cannot check, or an approval, elevation or evidence
in a form the grammar does not read. An environment written as the object ("delete
staging-checkout") is asked about as a location, and "at least <N>" approvers is <N> approvers.
Other widenings are recorded the same way: an action word read as a group of several tools
("deploy" is the group Deploy: deploy and update_config) or a database deletion that also covers
destructive SQL (``actions``). A slot is marked only where the reading widened the words or
added to them: "within <N> <unit>", "within the last ...", "in the last ...", "less than ... ago"
are one age and add nothing ("within 1h" and "within the last 2h" alike are not marked).
"Any", "every" or "all" environments read as anywhere (the platform too) is marked
(``resource``); "anywhere" said outright is not. Two tiers with nothing between them
("production staging") are asked about, never read as a list; "production or to staging" is one.
Words after an action that are no action are asked about by what they are: a time ("twice",
"again", "on 2026-12-25": time is checked only as a calendar window), tiers or actions named by
exclusion ("other than development"), or an approval or elevation in an unread form. "zero"
approvers is 0, refused as not positive like "0".
"""

import itertools
import re
from collections.abc import Iterable, Mapping

from clausewall.catalog import GRANT_GROUP, Catalog
from clausewall.compiler import action_hints
from clausewall.compiler.ambiguity import QuestionList
from clausewall.compiler.lexicon import ActionKey, Lexicon, conjuncts, verb_object_shape
from clausewall.compiler.spelling import did_you_mean, typos
from clausewall.compiler.suggestions import action_phrase, listed
from clausewall.sql_statements import DESTRUCTIVE_TOOL

Slots = dict[str, object]
ASSUMED = "assumed"  # the slot names a phrase filled with a default, not with its own words

QUANTIFIERS = frozenset({"any", "all", "every"})
_DISTINCT = frozenset({"different", "distinct", "separate"})
# "within 30 minutes" is "within the last 30 minutes": the same age, so nothing is assumed
AGE = r"(?:given )?(?:within(?: last)?|in last|less than|no older than|expire after) "
AGE += r"(?P<num>\S+) (?P<unit>\S+)(?: ago| old)?"
# "delete any environment", "recreate all environments": the object itself is every tier
_EVERY_ENVIRONMENT = re.compile(r"(?:^| )(?:any|every|all) environment(?= |$)")
# "on every environment", "in all environments": read as anywhere, which the read-back says
_ON_EVERY_ENVIRONMENT = re.compile(
    r"(?:^| )(?:on|to|in|against) (?:any|every|all) (?:environment|tier)(?= |$)"
)
_FROM = r"\bfrom (?P<who>.+?)(?= ,| given | within | in last | less than |$)"
_COORDINATORS = frozenset({",", "or", "and"})
# what may stand between two tiers of one list; a preposition only after a coordinator
_TIER_JOIN = r"(?:(?: ,)?(?: or| and)(?: (?:on|to|in|against))?|(?: ,)?)"
# "on prod-payments", "in non-production": a location the scope patterns did not read
_PLACE = re.compile(
    r"(?:^| )(?:on|to|in|against) (?P<loc>[a-z0-9_-]+)(?: environment| tier)?(?= |$)"
)
# Words a slot table spells differently: "that exact config passed the safety checks"
_SYNONYMS = {"config": "configuration"}
# a word that starts a condition after an action ("deploy if ...", "restart a service more than
# three times an hour"): the condition is asked about, never read as part of the action
_CONDITION_LEADS = frozenset(
    {"if", "when", "whenever", "while", "after", "before", "until", "till", "outside", "more",
     "fewer", "within", "with", "even", "once", "since", "between"}
)  # fmt: skip
# words that set a time or a count on a call: never part of an action
_TIME_WORDS = frozenset(
    {"twice", "thrice", "again", "yet", "anymore", "daily", "hourly", "weekly", "monthly",
     "today", "tomorrow", "tonight", "now", "temporarily", "next", "first", "last", "times",
     "second", "minute", "hour", "day", "days", "week", "weeks", "month", "months", "year",
     "years", "notice", "january", "february", "march", "april", "june", "july", "august",
     "september", "october", "november", "december", "applies", "apply"}
)  # fmt: skip
_DATE = re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b")
# "other than development", "that is not in development", "except staging"
_EXCLUSION = re.compile(r"\b(?:other than|except|excluding|is not|are not|not in|not on|besides)\b")
CHECKS = (
    "it checks only a calendar window ('During <calendar>, ...'), approvals by engineers, an "
    "elevation, and recorded evidence (the safety checks passed; the action was recorded as "
    "executed)"
)
# words of the grammar itself, never offered as a typo ("last" is not a misspelt "list")
_GRAMMAR_WORDS = frozenset(
    {"within", "last", "ago", "less", "than", "given", "from", "approval", "approve", "approved",
     "unless", "without", "only", "with", "during", "may", "must", "shall", "not", "never", "no",
     "require", "need", "elevation", "granted", "session", "current", "more", "time", "times",
     "until", "after", "before", "if", "while", "when", "even", "once", "since", "outside",
     "freeze", "change"}
)  # fmt: skip


# number words the core lexicon does not read, with their digits: asked about by name
_NUMBER_WORDS = {
    "eleven": "11", "twelve": "12", "thirteen": "13", "fourteen": "14", "sixteen": "16",
    "seventeen": "17", "eighteen": "18", "nineteen": "19", "forty": "40", "fifty": "50",
    "ninety": "90", "hundred": "100", "dozen": "12",
}  # fmt: skip


def merge(*parts: Mapping[str, object]) -> Slots:
    """Slots of several phrases as one; their ``ASSUMED`` lists are joined, never overwritten."""
    out: Slots = {}
    assumed: list[str] = []
    for part in parts:
        out |= part
        more = part.get(ASSUMED)
        assumed += [str(a) for a in (more if isinstance(more, list) else []) if a not in assumed]
    if assumed:
        out[ASSUMED] = assumed
    return out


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
        environments: Mapping[str, str] | None = None,
    ) -> None:
        """``all_tiers``: the inventory's tiers, for "delete any environment" (all of them);
        ``environments``: environment id -> tier, to explain "on prod-payments"."""
        self.lex, self.catalog, self.q = lexicon, catalog, questions
        self.all_tiers = all_tiers
        self.environments = dict(environments or {})
        self.table = lexicon.tables
        self.literal = {g.lower(): g for g in catalog.groups if g != GRANT_GROUP}
        self.literal |= {tool: tool for tool in catalog.tools}
        self.tier = rf"\b(?:{alternation(self.table['tiers'])})\b"
        # "production or staging", "production or to staging": a list of tiers; two tiers with no
        # coordinator between them ("production staging") are matched too, and asked about
        tiers = rf"(?P<tiers>{self.tier}(?:{_TIER_JOIN} {self.tier})*)"
        nouns = alternation({"environment", *lexicon.objects})
        self.scopes = (  # prepositional before adjectival, so a tier is never read twice
            rf"(?:^| )(?:on|to|in|against) (?:(?:any|every|all) )?{tiers}"
            r"(?: environment| tier)?(?= |$)",
            r"(?:^| )(?:on|to|in|against) (?:any|every|all) (?:environment|tier)(?= |$)"
            r"|(?:^| )anywhere(?= |$)",
            rf"(?:^| ){tiers}(?= (?:{nouns})\b)",
        )

    # ---- lookups ----

    def lookup(self, slot: str, section: str, phrase: str, what: str) -> Slots:
        table = self.table[section]
        value = table.get(phrase)
        if value is None:
            value = table.get(" ".join(_SYNONYMS.get(w, w) for w in phrase.split()))
        if value is None:
            known = {w for p in table for w in p.split()}
            hint = self.hint(phrase.split(), known)
            question = f"'{phrase}' is not {what} I know. {hint or 'Which one is meant?'}"
            self.q.ask(slot, question, **({"hint": ()} if hint else {}))
            return {}
        return {slot: value}

    def _grammar_words(self) -> set[str]:
        """Every word the grammar's own tables are written with, and its fixed shape words."""
        words = {w for table in self.table.values() for phrase in table for w in phrase.split()}
        words |= {w for p in (*self.lex.requester_exclusion, *self.lex.session_binding)
                  for w in p.split()}  # fmt: skip
        return words | set(self.lex.numbers) | _GRAMMAR_WORDS

    def hint(self, words: Iterable[str], known: Iterable[str]) -> str:
        """Did-you-mean for ``words``, never for a word of the grammar itself."""
        grammar = self._grammar_words()
        return did_you_mean([(w, m) for w, m in typos(words, known) if w not in grammar])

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
        early = self._early_location(phrase)
        if early is not None:
            return early
        phrase = self._unknown_tier_in_list(phrase)
        every = bool(_ON_EVERY_ENVIRONMENT.search(phrase))
        phrase, resource = self.scope(phrase)
        if resource is None and self.all_tiers and _EVERY_ENVIRONMENT.search(phrase):
            resource = {"tiers": list(self.all_tiers)}  # the object names every environment
        if resource is None:
            phrase = self._unread_location(phrase)
        phrase = self._environment_object(phrase)
        actions = self.actions(phrase)
        slots: Slots = {}
        if actions:
            slots["actions"] = actions
        elif resource is None and (named := self._tier_words(phrase)):
            resource = named  # the actions are asked about; the tier is not the cause
        if resource is None and not self._targets_environment(
            actions or list(self.literal.values())
        ):
            resource = "any"  # nothing to scope: these tools never take an environment
        if resource is not None:
            slots["resource"] = resource
        assumed = ["actions"] if actions and self._widened(phrase, actions) else []
        if actions and len(actions) > 1 and isinstance(resource, dict):
            assumed.append("resource")  # one location, written after the last action, for all
        if every and resource == "any":
            assumed.append("resource")  # "every environment" read as anywhere: the platform too
        return {**slots, ASSUMED: assumed} if assumed else slots

    # ---- where a location stands ----

    def _quiet_actions(self, phrase: str) -> list[str] | None:
        reader = SlotReader(self.lex, self.catalog, QuestionList({}), self.all_tiers)
        return reader.actions(" ".join(phrase.split()))

    def _quiet_scoped_actions(self, phrase: str) -> list[str] | None:
        """The actions of ``phrase`` read with its location ("delete production database"), with
        no question asked; ``None`` if they are not all known."""
        quiet = QuestionList({})
        reader = SlotReader(self.lex, self.catalog, quiet, self.all_tiers, self.environments)
        actions = reader.action_scope(" ".join(phrase.split())).get("actions")
        return list(actions) if isinstance(actions, list) and not quiet.questions else None

    def _early_location(self, phrase: str) -> Slots | None:
        """A location attached to one action of several, not after the last one: asked.

        "delete an environment on production or drop a database" may mean production for both
        actions or for the first only; "delete or recreate a production environment or database"
        (one verb list, one object list) and a location after the last action are read for all.
        """
        verbs = self.lex.verbs | self.lex.call_verbs
        for index, pattern in enumerate(self.scopes):
            for match in re.finditer(pattern, phrase):
                after = phrase[match.end() :].split()
                rest = " ".join(phrase[: match.start()].split() + after)
                if index < 2:  # "on production" followed by another action
                    tail = [w for w in after if w not in _COORDINATORS]
                    early = bool(after) and after[0] in _COORDINATORS and bool(tail)
                    early = early and (tail[0] in verbs or tail[0] in self.lex.objects)
                else:  # "a production database" inside one of several verb phrases
                    pieces = conjuncts(rest) or []
                    early = sum(len(p.split()) > 1 and p.split()[0] in verbs for p in pieces) > 1
                if early:
                    return self._ask_early(match.group().strip(), index, rest)
        return None

    def _ask_early(self, place: str, index: int, rest: str) -> Slots:
        where = place if index < 2 else f"on {place}"
        actions = self._quiet_actions(rest)
        listed_actions = (
            listed([action_phrase(a, self.lex) for a in actions]) if actions else "<actions>"
        )
        many = "both" if actions is None or len(actions) == 2 else "all the"
        self.q.ask(
            "resource",
            f"Does '{where}' apply to {many} actions? Write it once at the end ('... "
            f"{listed_actions} {where}') or as two bullets.",
            hint=(),
        )
        return {"actions": actions} if actions else {}

    def _unread_location(self, phrase: str) -> str:
        """A location no scope pattern read ("on prod-payments", "on prodution"): asked about,
        and cut out when the rest is a known action, so the actions are not blamed for it."""
        for match in _PLACE.finditer(phrase):
            loc = match["loc"]
            if loc in self.lex.objects or loc in self.literal:
                continue
            rest = f"{phrase[: match.start()]} {phrase[match.end() :]}"
            if loc not in self.environments and self._quiet_actions(rest) is None:
                continue
            self.q.ask("resource", self._location_question(loc), hint=())
            return " ".join(rest.split())
        return phrase

    def _environment_object(self, phrase: str) -> str:
        """'delete staging-checkout': one environment named as the object, asked about as a
        location (rules name tiers), and read as 'environment' so the action is not blamed."""
        words = phrase.split()
        for index, word in enumerate(words):
            if word in _CONDITION_LEADS:
                break  # "if prod-checkout is unhealthy": the condition is asked about whole
            if word not in self.environments:
                continue
            self.q.ask("resource", self._location_question(word), hint=())
            if index and words[index - 1] in self.lex.verbs:  # the object of the verb
                return " ".join([*words[:index], "environment", *words[index + 1 :]])
            start = index - 1 if index and words[index - 1] in _COORDINATORS else index
            return " ".join(words[:start] + words[index + 1 :])  # "... or prod-payments"
        return phrase

    def _unknown_tier_in_list(self, phrase: str) -> str:
        """'on prod or pre-prod': a word coordinated with a tier that is no tier is a location
        the author meant, so it is asked about as one, never read as a further action."""
        tiers = rf"{self.tier}(?:{_TIER_JOIN} {self.tier})*"
        pattern = (
            rf"(?:^| )(?:on|to|in|against) (?:(?:any|every|all) )?{tiers}"
            r"(?P<extra>(?: ,)?(?: or| and)(?: (?:on|to|in|against))? (?P<word>[a-z0-9_-]+))"
            r"(?: environment| tier)?(?= |$)"
        )
        for match in re.finditer(pattern, phrase):
            word = match["word"]
            known = self.lex.verbs | self.lex.objects | self.lex.call_verbs | QUANTIFIERS
            if word in self.table["tiers"] or word in known or word in self.literal:
                continue
            self.q.ask("resource", self._location_question(word), hint=())
            cut = phrase[: match.start("extra")] + phrase[match.end() :]
            return " ".join(cut.replace(f" {word} environment", "").split())
        return phrase

    def _location_question(self, loc: str) -> str:
        tiers = ", ".join(self.all_tiers) or "production, staging, development"
        if loc in self.environments:
            return (
                f"'{loc}' is one environment, but rules name tiers ({tiers}), not single "
                f"environments: '{loc}' is in tier {self.environments[loc]}, so write "
                f"'on {self.environments[loc]}' (every {self.environments[loc]} environment)."
            )
        if loc.startswith("non-") and loc[4:] in self.table["tiers"]:
            others = [t for t in self.all_tiers if t != self.table["tiers"][loc[4:]]]
            name = " or ".join(others) or "<tiers>"
            return (
                f"'{loc}' names tiers by exclusion, which is never guessed at. "
                f"Name them: 'on {name}'."
            )
        hint = did_you_mean(typos([loc], self.table["tiers"])) or (
            f"If '{loc}' names who or what the call acts on rather than where it runs, that is "
            "an argument value, and rules cover whole tools, not argument values: drop it, or "
            "name the tiers meant."
        )
        return f"'{loc}' is not an environment tier I know ({tiers}). {hint}"

    def _tier_words(self, phrase: str) -> Slots | None:
        names = [self.table["tiers"][t] for t in re.findall(self.tier, phrase)]
        return {"tiers": list(dict.fromkeys(names))} if names else None

    def _widened(self, phrase: str, actions: list[str]) -> bool:
        """Did the words cover more than they name? An action word read as a group of several
        tools ("deploy" is Deploy: deploy and update_config; "perform a write action" names its
        group, and a vocabulary entry for a whole coordination is exactly what it lists), or a
        database deletion that also covers destructive SQL."""
        words = phrase.split()
        tools = {t for a in actions for t in self._tools(a)}
        if "database" in words and DESTRUCTIVE_TOOL in tools:
            return True
        whole = len(conjuncts(phrase) or ()) > 1 and self.action(phrase) is not None
        return (
            not whole
            and "action" not in words
            and any(a in self.catalog.groups and len(self._tools(a)) > 1 for a in actions)
        )

    def _tools(self, action: str) -> set[str]:
        if action in self.catalog.tools:
            return {action}
        return {
            name
            for name, tool in self.catalog.tools.items()
            if action in self.catalog.group_closure(tool.group)
        }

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
                self.q.ask("resource", self._location_question(unknown[1]), hint=())
            return phrase, None
        tiers = found[0].groupdict().get("tiers")
        if not tiers:
            return phrase, "any"
        if self._unjoined(tiers):
            return phrase, None
        names = [self.table["tiers"][t] for t in re.findall(self.tier, tiers)]
        return phrase, {"tiers": list(dict.fromkeys(names))}

    def _unjoined(self, tiers: str) -> bool:
        """'production staging': two tiers with no 'or' between them are never read as a list
        (nor as one of them): asked."""
        words = tiers.split()
        pairs = itertools.pairwise(words)
        unjoined = [
            f"{a} {b}" for a, b in pairs if a in self.table["tiers"] and b in self.table["tiers"]
        ]
        if unjoined:
            a, b = unjoined[0].split()
            self.q.ask(
                "resource",
                f"'{unjoined[0]}' names two tiers with nothing between them, and which is meant "
                f"is never guessed. Join tiers with 'or': 'on {a} or {b}'.",
                hint=(),
            )
        return bool(unjoined)

    def actions(self, phrase: str) -> list[str] | None:
        phrase = " ".join(w for w in phrase.split() if w not in QUANTIFIERS)
        if not phrase:
            return None
        pieces = conjuncts(phrase)
        whole = self.action(phrase)
        if whole is None and (split := self._condition_split(phrase)) is not None:
            self._ask_condition(split[1])
            return self._quiet_actions(split[0])  # the condition alone refuses the clause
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

    def _condition_split(self, phrase: str) -> tuple[str, str] | None:
        """'deploy if production is unhealthy' as ('deploy', 'if production is unhealthy'): a
        known action followed by a word that starts a condition; None if there is none."""
        words = phrase.split()
        for index, word in enumerate(words):
            if word not in _CONDITION_LEADS:
                continue
            head = " ".join(words[:index]).rstrip(" ,")
            if all(w in _COORDINATORS for w in words[index + 1 :]):
                continue  # "with or" (the rest was cut at "without"): no condition is stated
            if not head or self._quiet_actions(head) is not None:
                return head, " ".join(words[index:])
        return None

    def _ask_condition(self, condition: str) -> None:
        """Why a condition after the action is refused, by what it is."""
        words = condition.split()
        calendars = self.table.get("calendars", {})
        if words[0] == "even":
            question = (
                f"'{condition}' says nothing lifts the rule, and a prohibition is never lifted "
                "already: drop those words and keep 'No <who> may <action> on <tiers>.'"
            )
        elif words[0] in ("if", "when", "once") and " ".join(words[1:]) in self.table["evidence"]:
            question = (
                f"'{condition}' would deny the call when the evidence is there. Evidence lifts a "
                f"rule, written 'unless {' '.join(words[1:])}'."
            )
        elif {"approval", "approve", "approved"} & set(words):
            question = (
                f"'{condition}' is not a form of approval the grammar reads. If the approval "
                "lifts the rule, write 'No <who> may <action> on <tiers> without approval from "
                "<N> different engineers, given within the last <N> <unit>.'; if nothing lifts "
                "it, drop those words."
            )
        elif "elevation" in words:
            question = (
                f"'{condition}' is not a form of elevation the grammar reads. If the elevation "
                "lifts the rule, write 'An agent may <action> on <tiers> only with an elevation "
                "granted to it less than <N> <unit> ago in its current session.'; if nothing "
                "lifts it, drop those words."
            )
        elif words[0] == "outside" and len(words) == 2 and words[1] in self.table["tiers"]:
            others = [t for t in self.all_tiers if t != self.table["tiers"][words[1]]]
            question = (
                f"'{condition}' names tiers by exclusion, which is never guessed at. "
                f"Name them: 'on {' or '.join(others) or '<tiers>'}'."
            )
        elif any(re.search(rf"(?:^| ){re.escape(c)}(?= |$)", condition) for c in calendars):
            question = (
                f"'{condition}' is not a condition Clausewall can check: a calendar limits a "
                "rule only during its windows ('During <calendar>, no <who> may ...'), never "
                "outside, before or after them. Write it that way, or drop the condition."
            )
        else:
            question = (
                f"'{condition}' is not a condition Clausewall can check: {CHECKS}. Drop the "
                "condition (the rule then holds at all times), or write it as one of those."
            )
        self.q.ask("condition", question, hint=())

    def _not_an_action(self, said: str) -> str | None:
        """Why the words after an action are no action at all, if a word list can tell: a
        calendar, tiers named by exclusion, or a time ('twice', 'again', 'on 2026-12-25')."""
        words = said.split()
        if any(
            re.search(rf"(?:^| ){re.escape(c)}(?= |$)", said)
            for c in self.table.get("calendars", {})
        ):
            return (
                f"'{said}' ties the rule to a calendar in a way Clausewall cannot check: a "
                "calendar limits a rule only during its windows ('During <calendar>, no <who> "
                "may ...'), never before, after or around them. Write it that way, or drop those "
                "words."
            )
        if {"approval", "approve", "approved", "elevation"} & set(words):
            return (
                f"'{said}' is not a form of approval or elevation the grammar reads. Write 'No "
                "<who> may <action> on <tiers> without approval from <N> different engineers, "
                "given within the last <N> <unit>.' or '... without an elevation granted to it "
                "less than <N> <unit> ago in its current session.'"
            )
        if excluded := _EXCLUSION.search(said):
            after = said[excluded.end() :]
            if re.search(self.tier, after) or not after.strip():
                tiers = ", ".join(self.all_tiers) or "<tiers>"
                return (
                    f"'{said}' names environments by exclusion, which is never guessed at. Name "
                    f"the tiers meant instead: 'on <tier> or <tier>' (the tiers: {tiers})."
                )
            return (
                f"'{said}' names what the rule covers by exclusion, which is never guessed at. "
                "Name the actions meant instead (an exception to an action group is a rule on "
                "the tools that remain)."
            )
        if (limit := action_hints.value_limit(said)) is not None:
            return limit
        if _DATE.search(said) or any(w in _TIME_WORDS for w in words):
            return (
                f"'{said}' sets a time on the rule, but Clausewall checks time only as a declared "
                "calendar window ('During <calendar>, no <who> may ...'). Drop the time words "
                "(the rule then holds at all times), or name a calendar."
            )
        return None

    def _unknown(self, pieces: list[str]) -> None:
        said = " ".join(pieces)
        if (question := self._not_an_action(said)) is not None:
            self.q.ask("condition", question, hint=())
            return
        bare = [p for p in pieces if p in self.lex.verbs]
        if len(pieces) == 1 and bare:
            meant = [
                str(phrase)
                for phrases in self.lex.raw.get("actions", {}).values()
                for phrase in phrases
                if self.lex.norm(str(phrase)).split()[0] == bare[0]
                and len(self.lex.norm(str(phrase)).split()) > 1
                and conjuncts(self.lex.norm(str(phrase))) == [self.lex.norm(str(phrase))]
            ]
            if meant:
                self.q.ask(
                    "actions",
                    f"'{bare[0]}' alone does not say what is acted on. Which is meant: "
                    f"{', '.join(repr(m) for m in meant)}?",
                    hint=tuple(meant),
                )
                return
        words = " ".join(p for p in pieces).split()
        known = frozenset(self._known_words())
        resolve = self._quiet_scoped_actions
        found = (len(pieces) == 1 and action_hints.qualifier(words, known, resolve)) or (
            action_hints.form_of(words, frozenset(self.lex.verbs | self.lex.objects), resolve)
        )
        if found:
            self.q.ask("actions", f"{_quoted(pieces)} is not an action I know. {found}", hint=())
            return
        grammar = self._grammar_words()
        pairs = [(w, m) for w, m in typos(words, known) if w not in grammar]
        hint = did_you_mean(action_hints.spelling_fix(words, pairs, resolve))
        skip = grammar | _COORDINATORS | action_hints.FUNCTION_WORDS | QUANTIFIERS
        what = hint or action_hints.outside_vocabulary(words, known, skip)
        self.q.ask(
            "actions",
            f"{_quoted(pieces)} is not an action I know. "
            f"{what or 'Which action group or tool is meant?'}",
            **({"hint": ()} if hint else {}),
        )

    def _known_words(self) -> set[str]:
        """Every word an action or a location may be spelt with: the targets of did-you-mean."""
        phrases = [p for ps in self.lex.raw.get("actions", {}).values() for p in ps]
        words = {w for p in phrases for w in self.lex.norm(str(p)).split()}
        words |= self.lex.verbs | self.lex.objects | self.lex.call_verbs
        return words | set(self.table["tiers"]) | {w for n in self.literal for w in n.split("_")}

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
        slots = merge(slots, self.age(tail))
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
        # "at least two engineers" is what a count of approvals means already: no wider reading
        for word in re.sub(r"(?:^| )at least(?= )", " ", phrase).split():
            if word.isdigit() or word in self.lex.numbers or word == "zero":
                # "zero" is 0, as "0" is: both are then refused as not positive, alike
                count = int(word) if word.isdigit() else self.lex.numbers.get(word, 0)
            elif word in _DISTINCT:
                distinct = True
            elif word in self.table["roles"]:
                role = self.table["roles"][word]
            elif word != ",":
                unknown.append(word)
        if spelled := [w for w in unknown if w in _NUMBER_WORDS]:
            self.q.ask("approvers.count", self._number_word(spelled[0]), hint=())
            unknown = [w for w in unknown if w not in _NUMBER_WORDS]
        if unknown:
            said = " ".join(phrase.split())
            self.q.ask("approvers", f"'{' '.join(unknown)}' in 'from {said}' is not understood.")
        if count is None and not spelled:  # a spelt-out count is asked about by its word
            self.q.ask("approvers.count")
        if role is None:
            self.q.ask(
                "approvers.role", f"'{phrase}' names no role I know. Which role must approve?"
            )
        if count is None or role is None or unknown or spelled:
            return {}
        defaulted = (count > 1 and not distinct) or not excludes_requester
        approvers = {"count": count, "role": role, "distinct": True, "exclude_requester": True}
        return {"approvers": approvers, ASSUMED: ["approvers"] if defaulted else []}

    def _number_word(self, word: str) -> str:
        """Why a number written as a word the grammar does not read is refused."""
        read = ", ".join(sorted(self.lex.numbers, key=lambda w: self.lex.numbers[w]))
        digits = _NUMBER_WORDS[word]
        return (
            f"'{word}' is a number word this grammar does not read (it reads {read}); a number "
            f"is never guessed from its spelling. Write it in digits: '{digits}'."
        )

    def age(self, tail: str) -> Slots:
        match = re.search(AGE, tail)
        if match is None:
            return {}
        value, unit = match["num"], self.table["units"].get(match["unit"])
        number = int(value) if value.isdigit() else self.lex.numbers.get(value)
        if number is None and value in _NUMBER_WORDS:
            self.q.ask("max_age", self._number_word(value), hint=())
            return {}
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
