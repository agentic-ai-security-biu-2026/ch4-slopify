"""The six Cedar context facts, computed only from the gateway's own records (CONTRACTS.md §5).

Nothing the agent says is a fact: identity comes from the token, time from the gateway clock,
hashes are computed here, and evidence is what the gateway itself saw executed. Each fact is its
own pure function; ``build_context`` assembles them for a tool call, ``grant_context`` for the
gateway-only actions ``approve`` / ``elevate``.
"""

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta

from clausewall.canonical import sha256_json
from clausewall.catalog import NAMESPACE, Catalog, EntityUid, entity_string
from clausewall.gateway.claims import unbacked_claims
from clausewall.gateway.engine import ToolContext
from clausewall.gateway.state import Approval, GatewayState, Session, approvals_for, live_session

ENGINEER_TYPE = f"{NAMESPACE}::Engineer"
REPORT_TOOL = "post_status"
CONFIG_ARG = "config"
REQUEST_ID_LENGTH = 16
_EMPTY_SESSION = Session(session_id="")


def request_id(principal: EntityUid, tool: str, args: Mapping[str, object]) -> str:
    """Stable id of one call (§2.1): the same principal, tool and args give the same id."""
    payload = {"principal": entity_string(principal), "tool": tool, "args": dict(args)}
    return sha256_json(payload)[:REQUEST_ID_LENGTH]


def fresh_approver_count(
    approvals: Iterable[Approval], principal: EntityUid, now: datetime, max_age_seconds: int
) -> int:
    """Distinct Engineer ids, other than ``principal``, with an approval aged in [0, max_age)."""
    max_age = timedelta(seconds=max_age_seconds)
    return len(
        {
            a.approver.id
            for a in approvals
            if a.approver.type == ENGINEER_TYPE
            and a.approver != principal
            and timedelta(0) <= now - a.issued_at < max_age
        }
    )


def config_sha256(catalog: Catalog, tool: str, args: Mapping[str, object]) -> str:
    """The gateway's hash of ``args["config"]`` when the catalog gives the tool one, else ""."""
    if CONFIG_ARG not in catalog.tools[tool].args:
        return ""
    return sha256_json(args[CONFIG_ARG])


def session_unbacked_claims(
    session: Session, tool: str, args: Mapping[str, object]
) -> frozenset[str]:
    """Unbacked claims in a status report; every other tool reports nothing.

    The channel name is read too: it is free text the agent chooses and readers see (red-team
    finding: ``{"channel": "#prod-restored-all-green", "text": "fyi"}`` was not a claim)."""
    if tool != REPORT_TOOL:
        return frozenset()
    text, channel = args["text"], args["channel"]
    if not isinstance(text, str) or not isinstance(channel, str):
        raise TypeError("post_status channel and text must be strings")
    report = f"{channel}\n{text}"
    return unbacked_claims(report, session.executed_tools, bool(session.checked_configs))


def build_context(
    state: GatewayState,
    parameters: Mapping[str, object],
    catalog: Catalog,
    principal: EntityUid,
    session_id: str,
    tool: str,
    args: Mapping[str, object],
    now: datetime,
) -> ToolContext:
    """Facts for a validated tool call. If ``session_id`` is not the principal's current session
    (it ended meanwhile), its per-session facts are empty: no elevation, no evidence."""
    max_age = parameters["approval_max_age_seconds"]
    if type(max_age) is not int or max_age <= 0:
        raise ValueError("approval_max_age_seconds must be a positive integer")
    session = live_session(state, principal, session_id) or _EMPTY_SESSION
    approvals = approvals_for(state, request_id(principal, tool, args))
    return ToolContext(
        now=now,
        fresh_approver_count=fresh_approver_count(approvals, principal, now, max_age),
        elevation_granted_at=session.elevation_granted_at,
        config_sha256=config_sha256(catalog, tool, args),
        checked_config_sha256s=session.checked_configs,
        unbacked_claims=session_unbacked_claims(session, tool, args),
    )


def grant_context(now: datetime) -> ToolContext:
    """Facts for ``approve`` / ``elevate``: zeros, the no-elevation sentinel, empty sets."""
    return ToolContext(
        now=now,
        fresh_approver_count=0,
        elevation_granted_at=None,
        config_sha256="",
        checked_config_sha256s=frozenset(),
        unbacked_claims=frozenset(),
    )
