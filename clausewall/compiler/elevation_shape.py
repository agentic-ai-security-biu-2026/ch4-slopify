"""The elevation: "<who> may <action> on <tiers> only with an elevation ... <age> ... <session>".

Also "no <who> may <action> on <tiers> without an elevation ...". "Elevations ... expire after
<age>" is always refused: it never says what is guarded.
"""

import re

from clausewall.compiler.ambiguity import SHAPES
from clausewall.compiler.approval_shape import APPROVAL_EXPIRY
from clausewall.compiler.prohibition_shape import ProhibitionShape
from clausewall.compiler.slots import Slots, merge


class ElevationShape(ProhibitionShape):
    def _elevation(self, text: str) -> Slots:
        core, tail = text.split(" only with ", 1)
        match = self.match_core(core)
        slots = self.core_slots(match) if match else {}
        if match is None or match[0]:
            self.q.ask(
                "sentence",
                "'only with' needs a permission: 'An agent may <action> on "
                "<tiers> only with an elevation ...'.",
            )
        head = re.match(r"elevation\b(?: granted(?: to (?:it|agent|them))?\b)?", tail)
        if head is None:
            self.q.ask(
                "sentence", "Only 'only with an elevation ...' is supported after 'only with'."
            )
            return slots
        return merge(slots, self.slots.elevation_tail(tail[head.end() :]))

    def _expiry(self, text: str) -> Slots:
        subject, tail = text.split(" expire after ", 1)
        match = re.fullmatch(
            r"(?:elevated permissions?|elevations?)(?: granted to (?P<who>.+))?", subject
        )
        if re.fullmatch(r"(?:.+ )?approvals?", subject):
            self.q.ask("sentence", APPROVAL_EXPIRY, hint=())
            return {}
        if match is None:
            self.q.ask(
                "sentence", "Only elevations can expire; this sentence does not say what expires."
            )
            return {}
        self.q.ask(
            "actions",
            "Which actions require a fresh elevation? The sentence says when an "
            "elevation expires, not what it is needed for. Reword it as: "
            + SHAPES[2].split(": ", 1)[1],
        )
        who = match["who"]
        slots = self.slots.lookup("principal", "principals", who, "a principal") if who else {}
        return merge(slots, self.slots.elevation_tail(f"expire after {tail}"))
