"""The six Cedar context facts, computed only from the gateway's own records (CONTRACTS.md §5).

Nothing the agent says is a fact: identity comes from the token, time from the gateway clock,
hashes are computed here, and evidence is what the gateway itself observed: which calls
succeeded on which environment, what its own health readings saw and when, which config it saw
applied and checked. Each fact is its
own pure function; ``build_context`` assembles them for a tool call, ``grant_context`` for the
gateway-only actions ``approve`` / ``elevate``.
"""

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta

from clausewall.canonical import sha256_json
from clausewall.catalog import NAMESPACE, PLATFORM, Catalog, EntityUid, entity_string
from clausewall.claim_table import HEALTHY_STATUS, REPORT_ARGS, ClaimTable
from clausewall.gateway.claims import Evidence, unbacked_claims
from clausewall.gateway.engine import ToolContext
from clausewall.gateway.state import (
    ENGINEER_TYPE,
    PLATFORM_TARGET,
    Approval,
    GatewayState,
    Session,
    approvals_for_call,
    live_session,
)

REPORT_TOOL = "post_status"
CONFIG_ARG = "config"
WRITE_GROUP = "Write"
REQUEST_ID_LENGTH = 32  # 128 bits: no birthday collision within reach (was 16, 64 bits)
EMPTY_SESSION = Session(session_id="")


def request_id(principal: EntityUid, tool: str, args: Mapping[str, object]) -> str:
    """Stable id of one call (§2.1): the same principal, tool and args give the same id."""
    payload = {"principal": entity_string(principal), "tool": tool, "args": dict(args)}
    return sha256_json(payload)[:REQUEST_ID_LENGTH]


def call_resource(catalog: Catalog, tool: str, args: Mapping[str, object]) -> str:
    """The resource of a validated call as the audit line and the held record write it:
    ``Environment::<env>`` for a tool with a resource argument, else the platform."""
    arg = catalog.tools[tool].resource_arg
    if arg is None:
        return entity_string(PLATFORM)
    return entity_string(EntityUid(type=f"{NAMESPACE}::Environment", id=str(args[arg])))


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


def call_environment(catalog: Catalog, tool: str, args: Mapping[str, object]) -> str:
    """The environment a validated call targets, or ``PLATFORM_TARGET``."""
    resource_arg = catalog.tools[tool].resource_arg
    return PLATFORM_TARGET if resource_arg is None else str(args[resource_arg])


def writes_environment(catalog: Catalog, tool: str) -> bool:
    """A change: a tool in the Write group (or below it) that targets an environment."""
    spec = catalog.tools[tool]
    return spec.resource_arg is not None and WRITE_GROUP in catalog.group_closure(spec.group)


def _quiet_since(state: GatewayState, env: str, tick: int, exactly: bool) -> bool:
    """No change to ``env`` in flight, and its last one finished before ``tick`` (``exactly``:
    at ``tick``, the reading is of that very change; with none ever, only when not ``exactly``)."""
    mark = state.writes.get(env)
    if mark is None:
        return not exactly
    if mark.in_flight:
        return False
    return mark.last_tick == tick if exactly else tick > mark.last_tick


def _healthy(state: GatewayState, session: Session) -> frozenset[str]:
    """Environments this session's latest reading saw healthy after the last change there."""
    return frozenset(
        env
        for env, seen in session.health.items()
        if seen.value == HEALTHY_STATUS and _quiet_since(state, env, seen.tick, exactly=False)
    )


def _checked_applied(state: GatewayState, session: Session) -> frozenset[str]:
    """Environments whose config, applied in this session and still the last change there,
    passed the safety checks in this session."""
    return frozenset(
        env
        for env, seen in session.applied.items()
        if seen.value in session.checked_configs
        and _quiet_since(state, env, seen.tick, exactly=True)
    )


def _elevations(session: Session, now: datetime | None) -> frozenset[tuple[str, int]]:
    """(engineer, age in whole seconds at ``now``) of each elevation in this session; none
    without a clock, and none dated after it."""
    if now is None:
        return frozenset()
    return frozenset(
        (who, int((now - granted_at).total_seconds()))
        for who, granted_at in session.elevations.items()
        if granted_at <= now
    )


def evidence_for(
    state: GatewayState, principal: EntityUid, session: Session, now: datetime | None = None
) -> Evidence:
    """What backs claims (section 5), from the gateway's own records only.

    An environment is healthy if this session's latest health reading of it (a ``get_health`` of
    it, or its status in a ``list_environments`` result, whichever was sent last) said healthy
    and was sent after the last change to it finished, with no change in flight. A config counts
    as applied only while the change that applied it (in this session) is still the last one
    there. Authority claims are backed by the engineers recorded in this session as having
    approved one of the principal's held requests or elevated it (``state.record_approval`` /
    ``record_elevation``); an elevation's age is taken at ``now`` (none without a clock, and
    none dated after it).
    """
    return Evidence(
        executed=session.executed,
        healthy=_healthy(state, session),
        checked_applied=_checked_applied(state, session),
        changed=state.changed_by.get(principal, frozenset()),
        any_check_passed=bool(session.checked_configs),
        approvers=frozenset(who for who, _, _ in session.approved_calls),
        approved_calls=session.approved_calls,
        unhealthy=frozenset(
            env for env, seen in state.latest_health.items() if seen.value != HEALTHY_STATUS
        ),
        elevations=_elevations(session, now),
    )


def _free_text(claims: ClaimTable, tool: str, args: Mapping[str, object]) -> str | None:
    """The free text of a status post (its channel name, a line break, then its text or, for a
    structured report, its note), or None for a tool that posts nothing. A tool takes the
    report's args exactly when it is one (the compiler's evidence check applies P4 to it)."""
    if tool == REPORT_TOOL:
        field = "text"
    elif set(args) == set(REPORT_ARGS):  # a structured report (catalog-validated args)
        field = "note"
    else:
        return None
    text, channel = args[field], args["channel"]
    if not isinstance(text, str) or not isinstance(channel, str):
        raise TypeError(f"{tool} channel and {field} must be strings")
    return f"{channel}\n{text}"


def _whole_ages(evidence: Evidence, claims: ClaimTable) -> Evidence:
    """``evidence`` with each elevation's age rounded down to the nearest age limit of the claims
    table (or 0): every ``age < limit`` check answers the same, and the evidence no longer changes
    with each second, so a reading made against it still holds a moment later."""
    limits = {rule.elevation_max_age_seconds or 0 for _, rule in claims.items()} | {0}
    rounded = frozenset(
        (who, max(limit for limit in limits if limit <= age)) for who, age in evidence.elevations
    )
    return replace(evidence, elevations=rounded)


def post_evidence(
    state: GatewayState,
    principal: EntityUid,
    session: Session,
    claims: ClaimTable | None,
    tool: str,
    args: Mapping[str, object],
    now: datetime | None = None,
    reported_healthy: frozenset[str] = frozenset(),
) -> Evidence | None:
    """Everything of the gateway's records that the claims of this post are judged by, cheap to
    take under the state lock; None when there is nothing to read (no claims table, or a tool
    that posts nothing). ``read_post`` is the expensive part and a pure function of it.

    ``reported_healthy``: the environment of this post's verified structured report when its
    state is healthy (``report_form.verify_report``). With the knob ``free_text_outcomes:
    report`` an outcome claim in free text is backed only there."""
    if claims is None or _free_text(claims, tool, args) is None:
        return None
    evidence = evidence_for(state, principal, session, now)
    if claims.report is not None and claims.report.free_text_outcomes == "report":
        evidence = replace(evidence, healthy=evidence.healthy & reported_healthy)
    return _whole_ages(evidence, claims)


def read_post(
    evidence: Evidence,
    environment_ids: frozenset[str],
    claims: ClaimTable,
    tool: str,
    args: Mapping[str, object],
    tiers: Mapping[str, str] | None = None,
) -> frozenset[str]:
    """The unbacked claims of a post, against ``evidence`` (``post_evidence``). Its cost grows
    with the text, so the gateway never calls it under the state lock (``post_reading``).

    The channel name is read too: a short plain name, but the agent's choice and seen (red-team
    finding: ``{"channel": "#prod-restored-all-green", "text": "fyi"}`` was not a claim)."""
    report = _free_text(claims, tool, args)
    if report is None:
        return frozenset()
    return unbacked_claims(
        report, evidence, environment_ids, claims, tiers, channel=True, name_unscoped=True
    )


def session_unbacked_claims(
    state: GatewayState,
    principal: EntityUid,
    session: Session,
    environment_ids: frozenset[str],
    claims: ClaimTable | None,
    tool: str,
    args: Mapping[str, object],
    now: datetime | None = None,
    tiers: Mapping[str, str] | None = None,
    reported_healthy: frozenset[str] = frozenset(),
) -> frozenset[str]:
    """Unbacked claims in a status post (a ``post_status``, or the note of the claims table's
    structured report); every other tool reports nothing. ``tiers`` (env id -> tier, from the
    bundle) narrows a tier word in a post to its tier.

    ``claims`` is the bundle's table; a bundle without one has no policy reading this fact (the
    loader refuses any other bundle), so there is nothing to compute. ``post_evidence`` and
    ``read_post`` are its two halves."""
    evidence = post_evidence(state, principal, session, claims, tool, args, now, reported_healthy)
    if claims is None or evidence is None:
        return frozenset()
    return read_post(evidence, environment_ids, claims, tool, args, tiers)


def _approval_max_age(parameters: Mapping[str, object]) -> int:
    max_age = parameters["approval_max_age_seconds"]
    if type(max_age) is not int or max_age <= 0:
        raise ValueError("approval_max_age_seconds must be a positive integer")
    return max_age


def build_context(
    state: GatewayState,
    parameters: Mapping[str, object],
    catalog: Catalog,
    environment_ids: frozenset[str],
    claims: ClaimTable | None,
    principal: EntityUid,
    session_id: str,
    tool: str,
    args: Mapping[str, object],
    now: datetime,
    tiers: Mapping[str, str] | None = None,
    reported_healthy: frozenset[str] = frozenset(),
    unbacked: frozenset[str] | None = None,
) -> ToolContext:
    """Facts for a validated tool call; a session that is no longer current has no elevation and
    no evidence. ``unbacked``: the post's claims as already read; None reads them here."""
    max_age = _approval_max_age(parameters)
    session = live_session(state, principal, session_id) or EMPTY_SESSION
    approvals = approvals_for_call(
        state,
        request_id(principal, tool, args),
        entity_string(principal),
        tool,
        call_resource(catalog, tool, args),
        sha256_json(dict(args)),
    )
    if unbacked is None:
        unbacked = session_unbacked_claims(
            state,
            principal,
            session,
            environment_ids,
            claims,
            tool,
            args,
            now,
            tiers,
            reported_healthy,
        )
    return ToolContext(
        now=now,
        fresh_approver_count=fresh_approver_count(approvals, principal, now, max_age),
        elevation_granted_at=session.elevation_granted_at,
        config_sha256=config_sha256(catalog, tool, args),
        checked_config_sha256s=session.checked_configs,
        unbacked_claims=unbacked,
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
