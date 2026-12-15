"""The evidence: "no <who> may <action> [on <tiers>] unless <evidence>".

"unless" people approve is the approval shape. Evidence said in other words than its entry's
first phrase ("unless it passed the safety checks") records ``evidence`` in ``assumed``, so the
read-back says which config and when. An elevation or an approval's minimum age written after
"unless" is refused with the form the grammar reads, not as unknown evidence.
"""

import re

from clausewall.compiler.approval_shape import UNLESS_APPROVED, ApprovalShape
from clausewall.compiler.slots import ASSUMED, Slots, merge

# evidence written in other words that say exactly the same (normalized): read as the entry
_EVIDENCE_SAID = {
    "safety check passed": "it passed safety check",
    "safety check have passed": "it passed safety check",
    "it has passed safety check": "it passed safety check",
    "configuration passed safety check": "it passed safety check",
    "config passed safety check": "it passed safety check",
}
_SAME_WORD = {"config": "configuration"}  # "that exact config" states the entry as written
_ELEVATED = re.compile(
    r"(?:it|agent|they) (?:was|were|is|are|has been|have been) elevated\b(?P<tail>.*)"
)
_AGE_LEAD = re.compile(r"(?:less than|within(?: last)?|in last) (?P<n>\S+) (?P<unit>\S+)")
_MIN_AGE = re.compile(r"\b(?:more than|over|at least) (?P<n>\S+) (?P<unit>\S+) ago\b")


def condition_question(condition: str) -> str | None:
    """An 'unless' condition that is an elevation or an approval's minimum age, written in a form
    the grammar does not read: the form it does read, never 'not evidence the gateway records'."""
    if _MIN_AGE.search(condition) and re.search(r"\b(?:approv|elevat)", condition):
        return (
            "'more than <N> <unit> ago' asks for an old approval or elevation, a waiting period, "
            "which the gateway does not check: each counts only while it is recent ('within the "
            "last <N> <unit>', 'less than <N> <unit> ago'). Write it that way, or drop the "
            "condition."
        )
    if elevated := _ELEVATED.fullmatch(condition):
        age = _AGE_LEAD.search(elevated["tail"])
        when = f"{age['n']} {age['unit']}s" if age else "<N> <unit>"
        return (
            "An elevation is written as the permission it grants: 'An agent may <action> on "
            f"<tiers> only with an elevation granted to it less than {when} ago in its current "
            "session.'"
        )
    return None


class EvidenceShape(ApprovalShape):
    def _unless(self, text: str, raw: str) -> tuple[str | None, Slots]:
        """'no <who> may <action> unless <evidence>', or unless people approve: the approval."""
        core, condition = text.split(" unless ", 1)
        slots = self.prohibition(core, "unless")
        if approvers := UNLESS_APPROVED.fullmatch(condition):
            tail = f" from {approvers['who'] or approvers['by']}{approvers['tail']}"
            return "approval", merge(slots, self.slots.approval_tail(tail))
        if (question := condition_question(condition)) is not None:
            self.q.ask("evidence", question, hint=())
            return "evidence", slots
        said = _EVIDENCE_SAID.get(condition, condition)
        written = re.search(r"\bunless\s+(?P<c>.+?)[.\s]*$", raw, re.IGNORECASE | re.DOTALL)
        shown = " ".join(written["c"].split()) if written else condition
        what = "evidence the gateway records"
        ev = self.slots.lookup("evidence", "evidence", said, what, shown=shown)
        return "evidence", merge(slots, ev, self._evidence_assumed(condition, ev))

    def _evidence_assumed(self, condition: str, ev: Slots) -> Slots:
        """'unless it passed the safety checks': which config, and when, are filled in from the
        evidence itself (that exact config, the requester's current session); the read-back
        says so. Only the first phrase of an evidence entry states it all."""
        value = ev.get("evidence")
        phrases = self.lex.raw.get("evidence", {}).get(value, []) if value else []
        said = " ".join(_SAME_WORD.get(word, word) for word in condition.split())
        stated = bool(phrases) and self.lex.norm(str(phrases[0])) == said
        return {ASSUMED: ["evidence"]} if value and not stated else {}
