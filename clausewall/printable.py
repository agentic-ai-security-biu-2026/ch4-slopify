"""Text from an audit line or a held request, made safe to print on a terminal or a page.

Every field of an audit line can hold what a caller sent (red-team finding: an unknown tool name
with ESC, CR and LF printed by ``clausewall audit show`` as a forged decision row). ``printable``
escapes every character Python does not call printable (controls, line and paragraph separators,
format characters such as bidi overrides, unassigned and private-use code points) as ``\\xNN``,
``\\uNNNN`` or ``\\UNNNNNNNN``; the space is the only white space kept.
"""


def _escaped(character: str) -> str:
    point = ord(character)
    if point < 0x100:
        return f"\\x{point:02x}"
    if point < 0x10000:
        return f"\\u{point:04x}"
    return f"\\U{point:08x}"


def printable(value: object) -> str:
    """``str(value)`` with every non-printable character escaped (module docstring)."""
    return "".join(c if c.isprintable() else _escaped(c) for c in str(value))
