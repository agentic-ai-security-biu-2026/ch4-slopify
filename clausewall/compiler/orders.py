"""A ban given as an order or as how things are done, put as "no <who> may <action>".

- "Reject (refuse, deny, block) any request [by <who>] to <action>";
- "Block (forbid, ban, stop) all <action>" at all times; "hold (pause, halt, suspend, freeze) all
  <action>" only in a rule limited to a calendar: without one it reports a state or asks for
  something to be done now, and is asked about;
- "<actions> [all] stop" in such a rule;
- "Nothing gets (is, may be) deployed to staging";
- "<who> do not (never, will not) <action>", "No one is to <action>", "<who> must refrain from
  <action>", "<who> has no business <action>".

As in ``stated_bans``, the action is moved only if it holds no second negation, "only" or
condition; what lifts or limits the rule ("unless ...", "during ...") is kept after it.
"""

import re
from collections.abc import Iterable

from clausewall.compiler.lexicon import Lexicon
from clausewall.compiler.stated_bans import ANYONE, OPEN

_TAIL = r"(?P<tail>(?: (?:during|unless|without) .+)?)"


def _alt(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) or "(?!)"


class Orders:
    def __init__(self, lex: Lexicon) -> None:
        verbs = _alt(lex.verbs | lex.call_verbs)
        self.who = {p: p for p in lex.tables["principals"] if p != "one"} | ANYONE
        who = _alt(self.who)
        act = rf"(?P<act>(?:{verbs})\b.*?)"
        some = r"(?:(?:any|every|all|each) )?"
        ask = r"(?:requests?|attempts?|calls?)"
        refuse = r"(?:reject|refuse|deny|block|decline|stop|prevent|forbid)"
        self.at_all_times = (
            re.compile(rf"{refuse} {some}{ask} (?:(?:by|from|of) (?P<who>{who}) )?to {act}{_TAIL}"),
            re.compile(rf"(?:block|forbid|ban|prohibit|disallow|deny) {some}{act}"
                       rf"(?: by (?P<who>{who}))?{_TAIL}"),
            re.compile(rf"(?P<who>{who}) (?:do|does|will) (?:not|never) {act}{_TAIL}"),
            re.compile(rf"(?P<who>{who}) never {act}{_TAIL}"),
            re.compile(rf"no (?P<who>one|{who}) (?:is|are) to {act}{_TAIL}"),
            re.compile(rf"(?P<who>{who}) must (?:refrain|abstain) from {act}{_TAIL}"),
            re.compile(rf"(?P<who>{who}) (?:has|have) no business {act}{_TAIL}"),
            re.compile(rf"nothing (?:(?:gets?|is|may be|is to be|may get) )?{act}{_TAIL}"),
        )  # fmt: skip
        self.in_a_window = (
            re.compile(rf"(?:hold|halt|pause|suspend|freeze|stop) {some}{act}{_TAIL}"),
            re.compile(rf"{some}{act}(?: all)? (?:must )?(?:stop|halt|pause|cease){_TAIL}"),
        )

    def __call__(self, text: str, window: bool) -> tuple[str, list[str]]:
        """``text`` as a prohibition, and the slots that were filled in."""
        for pattern in (*self.at_all_times, *(self.in_a_window if window else ())):
            match = pattern.fullmatch(text)
            if match is None or OPEN.search(match["act"]):
                continue
            said = match.groupdict().get("who")
            act, filled = match["act"], [] if said else ["principal"]
            if pattern is self.in_a_window[1] and " and " in act:
                act, filled = act.replace(" and ", " or "), [*filled, "actions"]
            who = self.who.get(said, said) if said else "one"
            return f"no {who} may {act}{match['tail']}", filled
        return text, []
