"""The approval: "<action> on <tiers> requires approval from <approvers>, ..., within last <age>".

Also "no <who> may <action> on <tiers> without approval from <approvers> ...", "unless <N>
<role>s approve ...", "unless approved by ...", "requires <N> <role> approvals" and "requires <N>
approvals from <role>s". An approval must state its number, role and recency. An approval rule
that names no one binds anyone, and records ``principal`` in ``assumed``.
"""

import re

from clausewall.compiler.prohibition_shape import ProhibitionShape
from clausewall.compiler.slots import ASSUMED, Slots, merge

# "unless two engineers approve [it] ...", "unless approved by two engineers ...": an approval
UNLESS_APPROVED = re.compile(
    r"(?:(?P<who>.+?) (?:approve|approves|approved|has approved|have approved)(?: it| them)?"
    r"|approved by (?P<by>.+?))(?P<tail>(?: , | given | within | in last | less than ).*|$)"
)
# "requires two engineer approvals", "requires two approvals from engineers", "requires
# approvals from ...": the approval shape, rewritten to "requires approval from <N> <role>". A
# count or a role left out stays left out, so it is asked ("requires two approvals").
_APPROVAL_NOUNS = (
    re.compile(r" (?P<verb>require|need) (?P<n>\S+) (?P<role>\S+) approvals?(?= |$)"),
    re.compile(r" (?P<verb>require|need) (?P<n>\S+) approvals? from (?P<role>\S+)(?= |$)"),
    re.compile(r" (?P<verb>require|need) approvals from(?P<n>)(?P<role>)(?= )"),
    re.compile(r" (?P<verb>require|need) (?P<n>\S+)(?P<role>) approvals?(?= |$)"),
    re.compile(r" (?P<verb>require|need)(?P<n>) (?P<role>\S+) approvals(?= |$)"),
)

APPROVAL_EXPIRY = (
    "An approval's lifetime is part of the approval rule, not a rule of its own: write the rule "
    "it holds, with its recency, 'No <who> may <action> on <tiers> without approval from <N> "
    "different engineers, neither of whom is the requester, given within the last <N> <unit>.' "
    "(All approval rules of a runbook share one window.)"
)


class ApprovalShape(ProhibitionShape):
    def _approval_noun(self, text: str) -> str:
        """'requires <N> <role> approvals' as 'requires approval from <N> <role>'; nothing else
        changes, so every word is still read by the approval shape."""
        for pattern in _APPROVAL_NOUNS:
            match = pattern.search(text)
            if match is None or not self._count_and_role(match["n"], match["role"]):
                continue
            who = " ".join(w for w in (match["n"], match["role"]) if w)
            head, tail = text[: match.start()], text[match.end() :]
            return f"{head} {match['verb']} approval from{' ' if who else ''}{who}{tail}"
        return text

    def _count_and_role(self, number: str, role: str) -> bool:
        """Each part that is present is a count or a role ("production approvals" is neither)."""
        counts = not number or number.isdigit() or number in self.lex.numbers
        return counts and (not role or role in self.lex.tables["roles"])

    def _approval(self, text: str) -> Slots:
        match = re.fullmatch(r"(?P<subject>.+?) (?:require|need) approval(?P<tail>.*)", text)
        if match is None:  # the approval marker matched, so this is not expected to happen
            self.q.ask("sentence", f"'{text}' is not read as '<who> require(s) approval ...'.")
            return {}
        anyone: Slots = {"principal": "anyone", ASSUMED: ["principal"]}  # no one is named
        subject = self.held_actions(match["subject"], forbidden=False)
        return merge(anyone, subject, self.slots.approval_tail(match["tail"]))
