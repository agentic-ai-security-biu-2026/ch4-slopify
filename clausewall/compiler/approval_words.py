"""Who approves, how many, and how recent: the words after "approval" and "elevation".

A number and a role must be written; "different" and the requester exclusion may be left out,
since the gateway enforces both anyway (recorded as assumed). "At least <N>" approvers is <N>.
"within <N> <unit>", "within the last ...", "in the last ..." and "less than ... ago" are one
age and add nothing.
"""

import re

from clausewall.compiler.slots import ASSUMED, Slots, SlotTables, alternation, merge, take

_DISTINCT = frozenset({"different", "distinct", "separate"})
# "within 30 minutes" is "within the last 30 minutes": the same age, so nothing is assumed
AGE = r"(?:given )?(?:within(?: last)?|in last|less than|no older than|expire after) "
AGE += r"(?P<num>\S+) (?P<unit>\S+)(?: ago| old)?"

_FROM = r"\bfrom (?P<who>.+?)(?= ,| given | within | in last | less than |$)"

# number words the core lexicon does not read, with their digits: asked about by name
_NUMBER_WORDS = {
    "eleven": "11", "twelve": "12", "thirteen": "13", "fourteen": "14", "sixteen": "16",
    "seventeen": "17", "eighteen": "18", "nineteen": "19", "forty": "40", "fifty": "50",
    "ninety": "90", "hundred": "100", "dozen": "12",
}  # fmt: skip


# "at least two engineers" is what a count of approvals means already, and so are "a minimum of
# two", "no fewer than two" and "any two": no wider reading
_AT_LEAST = re.compile(
    r"(?:^| )(?:at least|minimum of|no fewer than|any)(?= (?:\S+ ){1,2}?engineer\b)"
)


class ApprovalReader(SlotTables):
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
        distinct, unknown = False, []
        counts: list[int] = []
        roles: list[str] = []
        for word in _AT_LEAST.sub(" ", phrase).split():
            if word.isdigit() or word in self.lex.numbers or word == "zero":
                # "zero" is 0, as "0" is: both are then refused as not positive, alike
                counts.append(int(word) if word.isdigit() else self.lex.numbers.get(word, 0))
            elif word in _DISTINCT:
                distinct = True
            elif word in self.table["roles"]:
                roles.append(self.table["roles"][word])
            elif word != ",":
                unknown.append(word)
        self._said_twice(phrase, counts, roles)
        count = counts[-1] if counts else None
        role = roles[-1] if roles else None
        if spelled := [w for w in unknown if w in _NUMBER_WORDS]:
            self.q.ask("approvers.count", self._number_word(spelled[0]), hint=())
            unknown = [w for w in unknown if w not in _NUMBER_WORDS]
        if unknown:
            said = " ".join(phrase.split())
            self.q.ask("approvers", f"'{' '.join(unknown)}' in 'from {said}' is not understood.")
        if count is None and not spelled:  # a spelt-out count is asked about by its word
            self.q.ask("approvers.count")
        if role is None:
            self.q.ask("approvers.role", self._no_role(phrase.strip(), counts, unknown))
        if count is None or role is None or unknown or spelled:
            return {}
        defaulted = (count > 1 and not distinct) or not excludes_requester
        approvers = {"count": count, "role": role, "distinct": True, "exclude_requester": True}
        return {"approvers": approvers, ASSUMED: ["approvers"] if defaulted else []}

    def _no_role(self, phrase: str, counts: list[int], unknown: list[str]) -> str:
        """A count with no role ("needs one approval") lacks who approves; it is no unknown role."""
        if counts and not unknown:
            return (
                f"'{phrase}' says how many approvals are needed, but not whose. Only engineers "
                f"can approve: write 'approval from {phrase} engineer{'s' * (counts[-1] != 1)}'."
            )
        return f"'{phrase}' names no role I know. Which role must approve?"

    def _said_twice(self, phrase: str, counts: list[int], roles: list[str]) -> None:
        """Two different numbers or roles of approvers are asked about: neither is picked."""
        if len(set(counts)) > 1:
            self.q.ask(
                "approvers.count",
                f"'from {phrase.strip()}' gives more than one number of approvers "
                f"({', '.join(str(n) for n in dict.fromkeys(counts))}). Write the one meant.",
                hint=(),
            )
        if len(set(roles)) > 1:
            self.q.ask(
                "approvers.role",
                f"'from {phrase.strip()}' names more than one role "
                f"({', '.join(dict.fromkeys(roles))}). Write the one that must approve.",
                hint=(),
            )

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
        self.leftover(tail, "about the elevation")
        if session is None:  # the gateway honours no other: filled in, and the read-back says so
            return merge(slots, {"session_bound": True, ASSUMED: ["session_bound"]})
        return slots | {"session_bound": True}
