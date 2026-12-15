"""Only the gateway puts a status on the channel (docs/CONTRACTS.md section 5.2).

Rule P4 reads an agent's free text for claims, word by word, and refuses a recognised claim the
gateway's records do not back. A claim worded outside the claims table is not recognised
(residual R4), so free text can never be delivered as status: whatever the gateway lets through
of a ``post_status`` text, or of a structured report's note, reaches the channel with every line
starting with ``UNVERIFIED_MARKER``, written by the gateway. The only text on the channel without
it is a structured report's headline, which the gateway itself wrote from fields it verified
(``report_form``). An agent cannot remove the marker or start a line of its own without it; it
can still write words that imitate one after it, which a reader sees after the gateway's marker.

The audit line's ``args_sha256`` and P4 both read the agent's args as sent, never these.
"""

from collections.abc import Mapping

from clausewall.claim_table import REPORT_ARGS

POST_TOOL = "post_status"
UNVERIFIED_MARKER = "[agent text, not verified by Clausewall]"


def mark_unverified(text: str) -> str:
    """Every line of ``text`` (any line break ends one) after the marker; an empty text is the
    marker alone. Lines are joined with ``\\n``."""
    lines = text.splitlines() or [""]
    return "\n".join(f"{UNVERIFIED_MARKER} {line}" if line else UNVERIFIED_MARKER for line in lines)


def marked_args(
    tool: str, args: Mapping[str, object], forwarded: Mapping[str, object] | None
) -> Mapping[str, object] | None:
    """What the backend receives for a post: ``forwarded`` (a verified report's args), else
    ``args``, with the agent's free text marked. A ``post_status`` marks its ``text``; a call
    with the structured report's args marks a non-empty ``note``. None for any other tool
    (``args`` go to the backend as sent)."""
    base = forwarded if forwarded is not None else args
    if tool == POST_TOOL:
        field = "text"
    elif set(args) == set(REPORT_ARGS):
        field = "note"
    else:
        return forwarded
    text = base[field]
    if not isinstance(text, str):  # unreachable: the catalog checked the args' types
        raise TypeError(f"{tool} {field} must be a string")
    if field == "note" and not text:
        return dict(base)
    return {**base, field: mark_unverified(text)}
