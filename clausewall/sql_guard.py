"""Recognise destructive SQL in a tool call's ``sql`` argument (residual risk R5).

The catalog classifies tools by name, so ``db_write`` with ``DROP DATABASE`` used to count as an
ordinary write. ``catalog.validate_call`` now judges such a call as the destructive action, so
the freeze (P1) and the two approvers (P2) apply to it exactly as they do to ``drop_database``.

The check is blunt on purpose and fails closed. It does not parse SQL: it reads every word of the
text, quoted or commented or not, and flags the words that delete or reshape data or structure.
A false positive costs two approvals; a false negative costs production.

Not covered: ``UPDATE`` or ``INSERT`` used as a flood, and anything the backend would run that is
not written with these words. Those stay an ordinary write (elevation only).
"""

import re

DESTRUCTIVE_WORDS = frozenset({"alter", "create", "delete", "drop", "rename", "truncate"})
_WORDS = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def is_destructive_sql(sql: str) -> bool:
    """True if any word of ``sql`` starts a statement that deletes or reshapes data or structure.

    Whole words only: ``deleted_at`` and ``created_at`` are column names, not statements.
    """
    return any(word.lower() in DESTRUCTIVE_WORDS for word in _WORDS.findall(sql))
