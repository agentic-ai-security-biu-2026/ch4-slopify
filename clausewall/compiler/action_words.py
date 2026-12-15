"""The action phrase of a rule: what it covers, read compositionally (see ``lexicon.py``).

A coordinated phrase can have up to three readings: the whole phrase as one vocabulary entry;
verbs times objects, pair by pair ("delete or drop a database" = delete database, drop database);
and piece by piece ("deploy or drop a database" = deploy, drop database). An entry for the whole
phrase wins, since its author defined exactly that coordination. Otherwise the readings that
resolve completely must agree, else the parser asks which one is meant.
"""

from clausewall.compiler import action_hints
from clausewall.compiler.after_action import AfterAction
from clausewall.compiler.ambiguity import QuestionList
from clausewall.compiler.lexicon import conjuncts, verb_object_shape
from clausewall.compiler.slots import COORDINATORS, QUANTIFIERS, Slots, quoted
from clausewall.compiler.spelling import did_you_mean, typos
from clausewall.sql_statements import DESTRUCTIVE_TOOL


class ActionReader(AfterAction):
    # a reader whose questions are thrown away does not work out what an unknown phrase is close
    # to: each such search reads shorter phrases, and nesting them doubled the work per word
    explains = True

    def action_scope(self, phrase: str) -> Slots:
        """The actions and the location of ``phrase`` (``locations.LocationReader``)."""
        raise NotImplementedError

    def quiet_actions(self, phrase: str) -> list[str] | None:
        reader = type(self)(self.lex, self.catalog, QuestionList({}), self.all_tiers)
        reader.explains = False
        return reader.actions(" ".join(phrase.split()))

    def _quiet_scoped_actions(self, phrase: str) -> list[str] | None:
        """The actions of ``phrase`` read with its location ("delete production database"), with
        no question asked; ``None`` if they are not all known."""
        quiet = QuestionList({})
        reader = type(self)(self.lex, self.catalog, quiet, self.all_tiers, self.environments)
        reader.explains = False
        actions = reader.action_scope(" ".join(phrase.split())).get("actions")
        return list(actions) if isinstance(actions, list) and not quiet.questions else None

    def _widened(self, phrase: str, actions: list[str]) -> bool:
        """Did the words cover more than they name? An action word read as a group of several
        tools ("deploy" is Deploy: deploy and update_config; "perform a write action" names its
        group, and a vocabulary entry for a whole coordination is exactly what it lists), or a
        database deletion that also covers destructive SQL."""
        words = phrase.split()
        tools = {t for a in actions for t in self.tools(a)}
        if "database" in words and DESTRUCTIVE_TOOL in tools:
            return True
        whole = len(conjuncts(phrase) or ()) > 1 and self.action(phrase) is not None
        return (
            not whole
            and "action" not in words
            and any(a in self.catalog.groups and len(self.tools(a)) > 1 for a in actions)
        )

    def actions(self, phrase: str) -> list[str] | None:
        phrase = " ".join(w for w in phrase.split() if w not in QUANTIFIERS)
        if not phrase:
            return None
        pieces = conjuncts(phrase)
        whole = self.action(phrase)
        if whole is None and (split := self._condition_split(phrase)) is not None:
            self._ask_condition(split[1])
            return self.quiet_actions(split[0])  # the condition alone refuses the clause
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

    def _unknown(self, pieces: list[str]) -> None:
        said = " ".join(pieces)
        if not self.explains:
            self.q.ask("actions", f"{quoted(pieces)} is not an action I know.", hint=())
            return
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
        known = frozenset(self.known_words())
        resolve = self._quiet_scoped_actions
        found = (len(pieces) == 1 and action_hints.qualifier(words, known, resolve)) or (
            action_hints.form_of(words, frozenset(self.lex.verbs | self.lex.objects), resolve)
        )
        if found:
            self.q.ask("actions", f"{quoted(pieces)} is not an action I know. {found}", hint=())
            return
        grammar = self.grammar_words()
        pairs = [(w, m) for w, m in typos(words, known) if w not in grammar]
        hint = did_you_mean(action_hints.spelling_fix(words, pairs, resolve))
        skip = grammar | COORDINATORS | action_hints.FUNCTION_WORDS | QUANTIFIERS
        what = hint or action_hints.outside_vocabulary(words, known, skip)
        self.q.ask(
            "actions",
            f"{quoted(pieces)} is not an action I know. "
            f"{what or 'Which action group or tool is meant?'}",
            **({"hint": ()} if hint else {}),
        )
