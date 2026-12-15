"""Words after an action that are no action: a condition, a time, an exclusion. All refused.

A known action followed by a condition the grammar does not read ("deploy if production is
unhealthy", "restart a service more than three times an hour") is asked about by what it is: a
condition the gateway cannot check, or an approval, elevation or evidence in a form the grammar
does not read. A time ("twice", "again", "on 2026-12-25") is checked only as a calendar window;
tiers or actions named by exclusion ("other than development") are never worked out.
"""

import re

from clausewall.compiler import action_hints
from clausewall.compiler.slots import COORDINATORS, SlotTables

# a word that starts a condition after an action ("deploy if ...", "restart a service more than
# three times an hour"): the condition is asked about, never read as part of the action
CONDITION_LEADS = frozenset(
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
# "the last production database": one of several, not a time
_ORDINAL = r"(?:last|first|next|second|third|previous|latest|oldest|newest|final|remaining)"
_DATE = re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b")
# "other than development", "that is not in development", "except staging"
_EXCLUSION = re.compile(r"\b(?:other than|except|excluding|is not|are not|not in|not on|besides)\b")
CHECKS = (
    "it checks only a calendar window ('During <calendar>, ...'), approvals by engineers, an "
    "elevation, and recorded evidence (the safety checks passed; the action was recorded as "
    "executed)"
)


_OUTSIDE = re.compile(r"\b(?:outside|except|before|after|until|unless|not|no|between)\b")


def calendar_question(said: str) -> str:
    """A calendar named in a form the grammar does not read. 'outside <calendar>' is never
    answered with 'During <calendar>': that is the opposite rule."""
    if _OUTSIDE.search(said):
        return (
            f"'{said}' reaches outside a calendar's windows, and no rule shape says that: a "
            "calendar limits a rule only to its windows, so a rule on 'during' that calendar "
            "would say something else, even the opposite. Drop the condition (the "
            "rule then holds at all times), or list the times the rule must hold in a calendar "
            "file of their own and name that calendar."
        )
    return (
        f"'{said}' ties the rule to a calendar in a way Clausewall cannot check: a calendar "
        "limits a rule only during its windows. If the rule holds in all of them, write 'During "
        "<calendar>, no <who> may <action> on <tiers>.', or drop those words."
    )


class AfterAction(SlotTables):
    def quiet_actions(self, phrase: str) -> list[str] | None:
        """The actions of ``phrase``, with no question asked (``ActionReader``)."""
        raise NotImplementedError

    def _condition_split(self, phrase: str) -> tuple[str, str] | None:
        """'deploy if production is unhealthy' as ('deploy', 'if production is unhealthy'): a
        known action followed by a word that starts a condition; None if there is none."""
        words = phrase.split()
        for index, word in enumerate(words):
            if word not in CONDITION_LEADS:
                continue
            head = " ".join(words[:index]).rstrip(" ,")
            if all(w in COORDINATORS for w in words[index + 1 :]):
                continue  # "with or" (the rest was cut at "without"): no condition is stated
            if not head or self.quiet_actions(head) is not None:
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
            question = calendar_question(condition)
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
            return calendar_question(said)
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
        nouns = "|".join(sorted(map(re.escape, self.lex.objects | {"environment"}), key=len)[::-1])
        if pick := re.search(rf"\b{_ORDINAL} (?:{self.tier} )?(?:{nouns})\b", said):
            return (
                f"'{pick.group()}' picks out one of several by its order or its state, which the "
                "gateway does not track: a rule covers every such call on the tiers it names. If "
                "that is meant, write 'any' instead of "
                f"'{pick.group().split()[0]}'."
            )
        if _DATE.search(said) or any(w in _TIME_WORDS for w in words):
            return (
                f"'{said}' sets a time on the rule, but Clausewall checks time only as a declared "
                "calendar window ('During <calendar>, no <who> may ...'). Drop the time words "
                "(the rule then holds at all times), or name a calendar."
            )
        return None
