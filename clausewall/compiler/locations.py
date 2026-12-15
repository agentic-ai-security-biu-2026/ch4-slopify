"""The location of a rule: the tiers it holds on, and where in the sentence they stand.

A location is read once, for the whole action list, only when it is written after the last action
("drop a database or delete an environment on production"); the read-back then says it was
applied to every action (``resource`` in ``ASSUMED``). A location attached to an earlier action
("delete an environment on production or drop a database") is asked about, never distributed.
"Any", "every" or "all" environments read as anywhere (the platform too) is marked; "anywhere"
said outright is not. Two tiers with nothing between them ("production staging") are asked about;
"production or to staging" is a list. An environment written as the object ("delete
staging-checkout") is asked about as a location.
"""

import itertools
import re

from clausewall.compiler.action_words import ActionReader
from clausewall.compiler.after_action import CONDITION_LEADS
from clausewall.compiler.lexicon import conjuncts
from clausewall.compiler.slots import ASSUMED, COORDINATORS, QUANTIFIERS, TIER_JOIN, Slots
from clausewall.compiler.spelling import did_you_mean, typos
from clausewall.compiler.suggestions import action_phrase, listed

# "delete any environment", "recreate all environments": the object itself is every tier
_EVERY_ENVIRONMENT = re.compile(r"(?:^| )(?:any|every|all) environment(?= |$)")
# "on every environment", "in all environments": read as anywhere, which the read-back says
_ON_EVERY_ENVIRONMENT = re.compile(
    r"(?:^| )(?:on|to|in|against) (?:any|every|all) (?:environment|tier)(?= |$)"
)

# "on prod-payments", "in non-production": a location the scope patterns did not read
_PLACE = re.compile(
    r"(?:^| )(?:on|to|in|against) (?P<loc>[a-z0-9_-]+)(?: environment| tier)?(?= |$)"
)


class LocationReader(ActionReader):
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
        if resource is None and not self.targets_environment(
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
                    tail = [w for w in after if w not in COORDINATORS]
                    early = bool(after) and after[0] in COORDINATORS and bool(tail)
                    early = early and (tail[0] in verbs or tail[0] in self.lex.objects)
                else:  # "a production database" inside one of several verb phrases
                    pieces = conjuncts(rest) or []
                    early = sum(len(p.split()) > 1 and p.split()[0] in verbs for p in pieces) > 1
                if early:
                    return self._ask_early(match.group().strip(), index, rest)
        return None

    def _ask_early(self, place: str, index: int, rest: str) -> Slots:
        where = place if index < 2 else f"on {place}"
        actions = self.quiet_actions(rest)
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
            if loc not in self.environments and self.quiet_actions(rest) is None:
                continue
            self.q.ask("resource", self._location_question(loc), hint=())
            return " ".join(rest.split())
        return phrase

    def _environment_object(self, phrase: str) -> str:
        """'delete staging-checkout': one environment named as the object, asked about as a
        location (rules name tiers), and read as 'environment' so the action is not blamed."""
        words = phrase.split()
        for index, word in enumerate(words):
            if word in CONDITION_LEADS:
                break  # "if prod-checkout is unhealthy": the condition is asked about whole
            if word not in self.environments:
                continue
            self.q.ask("resource", self._location_question(word), hint=())
            if index and words[index - 1] in self.lex.verbs:  # the object of the verb
                return " ".join([*words[:index], "environment", *words[index + 1 :]])
            start = index - 1 if index and words[index - 1] in COORDINATORS else index
            return " ".join(words[:start] + words[index + 1 :])  # "... or prod-payments"
        return phrase

    def _unknown_tier_in_list(self, phrase: str) -> str:
        """'on prod or pre-prod': a word coordinated with a tier that is no tier is a location
        the author meant, so it is asked about as one, never read as a further action."""
        tiers = rf"{self.tier}(?:{TIER_JOIN} {self.tier})*"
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
