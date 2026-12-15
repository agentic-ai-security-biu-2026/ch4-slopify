"""What every slot reader shares: the slot values, the vocabulary lookups and the questions.

A slot reader turns one phrase of a sentence into slot values or asks about it. Nothing is
skipped: a word that no table or pattern accounts for is named in a question. The readers build
on ``SlotTables``: ``action_words.py`` (what the rule covers), ``locations.py`` (where),
``approval_words.py`` (who approves, and how recent); ``phrases.SlotReader`` is all of them.
"""

import re
from collections.abc import Iterable, Mapping

from clausewall.catalog import GRANT_GROUP, Catalog
from clausewall.compiler.ambiguity import QuestionList
from clausewall.compiler.lexicon import ActionKey, Lexicon
from clausewall.compiler.spelling import did_you_mean, typos

Slots = dict[str, object]
ASSUMED = "assumed"  # the slot names a phrase filled with a default, not with its own words

QUANTIFIERS = frozenset({"any", "all", "every"})

COORDINATORS = frozenset({",", "or", "and"})
# what may stand between two tiers of one list; a preposition only after a coordinator
TIER_JOIN = r"(?:(?: ,)?(?: or| and)(?: (?:on|to|in|against))?|(?: ,)?)"

# Words a slot table spells differently: "that exact config passed the safety checks"
_SYNONYMS = {"config": "configuration"}

# words of the grammar itself, never offered as a typo ("last" is not a misspelt "list")
_GRAMMAR_WORDS = frozenset(
    {"within", "last", "ago", "less", "than", "given", "from", "approval", "approve", "approved",
     "unless", "without", "only", "with", "during", "may", "must", "shall", "not", "never", "no",
     "require", "need", "elevation", "granted", "session", "current", "more", "time", "times",
     "until", "after", "before", "if", "while", "when", "even", "once", "since", "outside",
     "freeze", "change"}
)  # fmt: skip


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


def quoted(items: Iterable[str]) -> str:
    return ", ".join(f"'{item}'" for item in items)


class SlotTables:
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
        tiers = rf"(?P<tiers>{self.tier}(?:{TIER_JOIN} {self.tier})*)"
        nouns = alternation({"environment", *lexicon.objects})
        self.scopes = (  # prepositional before adjectival, so a tier is never read twice
            rf"(?:^| )(?:on|to|in|against) (?:(?:any|every|all) )?{tiers}"
            r"(?: environment| tier)?(?= |$)",
            r"(?:^| )(?:on|to|in|against) (?:any|every|all) (?:environment|tier)(?= |$)"
            r"|(?:^| )anywhere(?= |$)",
            rf"(?:^| ){tiers}(?= (?:{nouns})\b)",
        )

    # ---- lookups ----

    def lookup(self, slot: str, section: str, phrase: str, what: str, *, shown: str = "") -> Slots:
        """The table's value for ``phrase``, or a question naming it (``shown``: as written)."""
        table = self.table[section]
        value = table.get(phrase)
        if value is None:
            value = table.get(" ".join(_SYNONYMS.get(w, w) for w in phrase.split()))
        if value is None:
            known = {w for p in table for w in p.split()}
            hint = self.hint(phrase.split(), known)
            question = f"'{shown or phrase}' is not {what} I know. {hint or 'Which one is meant?'}"
            self.q.ask(slot, question, **({"hint": ()} if hint else {}))
            return {}
        return {slot: value}

    def grammar_words(self) -> set[str]:
        """Every word the grammar's own tables are written with, and its fixed shape words."""
        words = {w for table in self.table.values() for phrase in table for w in phrase.split()}
        words |= {w for p in (*self.lex.requester_exclusion, *self.lex.session_binding)
                  for w in p.split()}  # fmt: skip
        return words | set(self.lex.numbers) | _GRAMMAR_WORDS

    def hint(self, words: Iterable[str], known: Iterable[str]) -> str:
        """Did-you-mean for ``words``, never for a word of the grammar itself."""
        grammar = self.grammar_words()
        return did_you_mean([(w, m) for w, m in typos(words, known) if w not in grammar])

    def leftover(self, tail: str, where: str) -> None:
        rest = " ".join(w for w in tail.split() if w != ",")
        if rest:
            self.q.ask(
                "sentence",
                f"The words '{rest}' {where} were not understood, and dropping "
                "them could change the rule. Remove or reword them.",
            )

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

    def tools(self, action: str) -> set[str]:
        if action in self.catalog.tools:
            return {action}
        return {
            name
            for name, tool in self.catalog.tools.items()
            if action in self.catalog.group_closure(tool.group)
        }

    def known_words(self) -> set[str]:
        """Every word an action or a location may be spelt with: the targets of did-you-mean."""
        phrases = [p for ps in self.lex.raw.get("actions", {}).values() for p in ps]
        words = {w for p in phrases for w in self.lex.norm(str(p)).split()}
        words |= self.lex.verbs | self.lex.objects | self.lex.call_verbs
        return words | set(self.table["tiers"]) | {w for n in self.literal for w in n.split("_")}

    def targets_environment(self, actions: list[str]) -> bool:
        return any(
            tool.resource_arg
            for name, tool in self.catalog.tools.items()
            for action in actions
            if name == action or action in self.catalog.group_closure(tool.group)
        )
