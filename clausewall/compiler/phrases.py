"""Slot phrases: the pieces a rule shape cuts a sentence into, each consumed completely.

``SlotReader`` reads every slot of a rule: actions (``action_words.py``), what follows them
(``after_action.py``), the location (``locations.py``), approvers and ages (``approval_words.py``).
"""

from clausewall.compiler.approval_words import ApprovalReader
from clausewall.compiler.locations import LocationReader


class SlotReader(LocationReader, ApprovalReader):
    """Turns one phrase into slot values, or asks a question about it."""
