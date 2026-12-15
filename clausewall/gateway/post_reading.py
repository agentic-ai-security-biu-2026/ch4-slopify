"""Reading a post's claims without stalling the gateway (docs/CONTRACTS.md section 5, rule P4).

Reading free text costs far more than every other fact, so a post is capped at
``MAX_POST_CHARS`` and is never read under the state lock: the step that decides (``tool_call``)
takes the evidence under the lock and, if the post has not been read against exactly that
evidence, hands it out; the post is read here and the decision is tried again. Evidence that
changed meanwhile is a new reading, never a stale one. Posts are read one at a time: a burst of
them queues behind each other, not in front of every other call's CPU time.
"""

import threading
from collections.abc import Mapping
from dataclasses import dataclass

from clausewall.claim_table import REPORT_ARGS, ClaimTable
from clausewall.gateway import failure
from clausewall.gateway.channel_text import POST_TOOL
from clausewall.gateway.claims import Evidence
from clausewall.gateway.facts import read_post

MAX_POST_CHARS = 4096  # of a status post's text, or a structured report's note
POST_TOO_LONG = "post_too_long"
# a post whose evidence changed during each of this many readings is denied, not read for ever
MAX_READINGS = 5
EVIDENCE_CHANGED = "evidence_changed"
_ONE_AT_A_TIME = threading.Lock()


@dataclass(frozen=True)
class Reading:
    """The unbacked claims of one post against one ``evidence``; None: it could not be read."""

    evidence: Evidence
    unbacked: frozenset[str] | None


def post_too_long(tool: str, args: Mapping[str, object]) -> bool:
    """Whether the call's free text (catalog-validated args) is over ``MAX_POST_CHARS``."""
    if tool == POST_TOOL:
        text = args.get("text")
    elif set(args) == set(REPORT_ARGS):
        text = args.get("note")
    else:
        return False
    return isinstance(text, str) and len(text) > MAX_POST_CHARS


def read_claims(
    evidence: Evidence,
    environment_ids: frozenset[str],
    claims: ClaimTable,
    tool: str,
    args: Mapping[str, object],
    tiers: Mapping[str, str],
) -> Reading:
    """The post read against ``evidence``, outside the state lock. Never raises: a post that
    cannot be read has no set of unbacked claims, which is a deny."""
    try:
        with _ONE_AT_A_TIME:
            unbacked = read_post(evidence, environment_ids, claims, tool, args, tiers)
        return Reading(evidence, unbacked)
    except Exception as exc:
        failure.report(f"reading the claims of a {tool}", exc)
        return Reading(evidence, None)
