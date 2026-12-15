"""Only the gateway writes in a verified channel (docs/CONTRACTS.md section 5.2).

Rule P4 reads an agent's free text for claims, word by word, and refuses a recognised claim the
gateway's records do not back. A claim worded outside the claims table is not recognised
(residual R4), so no word an agent writes is ever posted in a verified channel: a ``post_status``
text and a structured report's note go to the one notes channel of the signed table, whatever
channel the call named, with every line starting with ``UNVERIFIED_MARKER``. A verified channel
receives only a report's headline, which the gateway wrote from fields it checked
(``report_form``). Both channel names come from the signed table, never from the call, so no
spelling of a channel name changes where words go.

An agent can still write words in the notes channel that imitate a headline; a reader sees them
after the gateway's marker. The audit line's ``args_sha256`` and P4 read the args as sent.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from clausewall.claim_types import (
    DELIVERED_HEADLINE,
    DELIVERED_NOTE,
    DELIVERED_TEXT,
    VERIFIED_VIA,
    ChannelRoutes,
)

UNVERIFIED_MARKER = "[agent text, not verified by Clausewall]"
NOTES_CHANNEL_FIELD = "notes_channel"  # in the forwarded report: where Slopify posts the note


def mark_unverified(text: str) -> str:
    """Every line of ``text`` (any line break ends one) after the marker; an empty text is the
    marker alone. Lines are joined with ``\\n``."""
    lines = text.splitlines() or [""]
    return "\n".join(f"{UNVERIFIED_MARKER} {line}" if line else UNVERIFIED_MARKER for line in lines)


@dataclass(frozen=True)
class Delivery:
    """What the backend receives for a post, and where each part of it goes (``delivered_to`` in
    the reply and on the decision line): values are channels and a tool of the signed table."""

    args: Mapping[str, object]
    delivered_to: Mapping[str, str]


def deliver_text(text: str, routes: ChannelRoutes, report_tool: str) -> Delivery:
    """A ``post_status``: its text, marked, to the notes channel."""
    return Delivery(
        {"channel": routes.notes, "text": mark_unverified(text)},
        {DELIVERED_TEXT: routes.notes, VERIFIED_VIA: report_tool},
    )


def deliver_report(
    channel: str, report: Mapping[str, object], note: str, routes: ChannelRoutes
) -> Delivery:
    """A verified report: its headline to the verified ``channel``, its note (if any), marked,
    to the notes channel."""
    if not note:
        return Delivery(
            {"channel": channel, "report": dict(report), "note": ""}, {DELIVERED_HEADLINE: channel}
        )
    routed = {**report, NOTES_CHANNEL_FIELD: routes.notes}
    return Delivery(
        {"channel": channel, "report": routed, "note": mark_unverified(note)},
        {DELIVERED_HEADLINE: channel, DELIVERED_NOTE: routes.notes},
    )


def delivery_notice(delivered_to: Mapping[str, str], routes: ChannelRoutes) -> str | None:
    """What the agent is told when its own words went to the notes channel."""
    part = DELIVERED_NOTE if DELIVERED_HEADLINE in delivered_to else DELIVERED_TEXT
    if part not in delivered_to:
        return None
    verified = ", ".join(routes.verified)
    via = delivered_to.get(VERIFIED_VIA)
    use = f" To reach {verified}, send a {via} that cites a receipt." if via else ""
    return (
        f"Your {part} was posted in {delivered_to[part]}, marked as not verified. "
        f"It was not posted in {verified}.{use}"
    )
