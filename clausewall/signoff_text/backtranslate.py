"""Back-translation of an IR rule into plain English, and the sign-off bound to that text.

The renderer is a fixed template (no LLM): same rule and data files in, byte-identical text out.
It spells out what the short clause leaves implicit: the concrete principals, tools and
environments the rule covers today, every time boundary, and the outcome. A human signs exactly
that text. Any later change to the rule, the catalog, the inventory, a calendar or the claims
table changes the text, so the stored signature no longer matches and the rule must not ship.
The claims rule (P4) prints every row of the claims table, with the evidence each claim needs:
the table decides what the rule enforces, so it is part of what is signed (rendered by
``backtranslate_claims``).
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

from clausewall.canonical import utc_text
from clausewall.catalog import Catalog, Inventory
from clausewall.claim_table import ClaimTable
from clausewall.ir import (
    AnyRule,
    ApprovalRule,
    Calendar,
    Duration,
    ElevationRule,
    EnvironmentScope,
    EvidenceRule,
    PendingSignoff,
    ProhibitionRule,
    Signoff,
    WindowRule,
)
from clausewall.signoff_text.backtranslate_claims import claims_lines, ids
from clausewall.signoff_text.definitions import covers_reread, definitions_sha256, rereads
from clausewall.sql_statements import WRITE_TOOL

STALE = (
    "stale: the stored statement no longer matches what the rule compiles to: the rule, catalog, "
    "inventory, calendar or claims table changed since sign-off"
)
# the stored back-translation was edited, while what the rule compiles to is what was signed
STALE_STORED = (
    "stale: the stored statement no longer matches what the rule compiles to, but the signed "
    "statement hash still matches today's: the stored back-translation in signoff.json was "
    "edited after signing; sign again"
)
STALE_TEXT = "stale: the sentence was edited since sign-off; read its new back-translation and sign"
MOVED = (
    "stale: the sentence is unchanged but moved ({old} -> {new}); where it stands is part of "
    "the signed text, so read the back-translation and sign it again"
)
# The first line of a back-translation: where the sentence stands, and the hash of its text.
_HEAD = re.compile(r"Clause \S+ \((?P<place>.+ line \d+), source sha256 (?P<sha>[0-9a-f]+)\):\n")
CLAIMS_EVIDENCE = "claims_backed_by_receipts"

_EVIDENCE = {
    "config_passed_safety_checks": (
        "the sha256 of the call's config, computed by the gateway, is among the configs for which "
        "the checker signed a passed run_safety_checks in the requester's current session. The "
        "checker is a separate service with its own key, which runs the checks itself; the "
        "platform's own word that a config passed never counts. A call without a config never "
        "passes."
    ),
}

_OUTCOME = {
    "deny": "Outcome: the call is denied.",
    "require_approval": (
        "Outcome: the call is held until approved: the gateway returns require_approval with a "
        "request id, and the identical call retried once enough approvals exist is no longer "
        "held by this rule."
    ),
}


def _age(duration: Duration) -> str:
    unit = duration.unit.removesuffix("s") if duration.value == 1 else duration.unit
    return f"{duration.value} {unit}"


def _who(rule: AnyRule, inventory: Inventory) -> str:
    agents = f"agents (today: {ids(inventory.agents)})"
    engineers = f"engineers (today: {ids(inventory.engineers)})"
    labels = {"agent": agents, "engineer": engineers, "anyone": f"anyone: {agents} and {engineers}"}
    return f"Who: {labels[rule.principal]}."


def _covered(rule: AnyRule, catalog: Catalog) -> set[str]:
    scoped = isinstance(rule.resource, EnvironmentScope)
    return {
        name
        for name, tool in catalog.tools.items()
        for action in rule.actions
        if (action == name or action in catalog.group_closure(tool.group))
        and (tool.resource_arg or not scoped)
    }


def _what(rule: AnyRule, catalog: Catalog) -> str:
    tools = _covered(rule, catalog)
    names = ", ".join(
        f"tool {action}" if action in catalog.tools else f"group {action}"
        for action in sorted(rule.actions)
    )
    return f"What: {names}, which today covers these tools: {ids(sorted(tools))}."


def _sql_lines(rule: AnyRule, catalog: Catalog) -> list[str]:
    """For a rule covering a tool of a SQL re-read (``db_write`` read as ``drop_database``, ...):
    one short line. How SQL is read, and how a re-read call is decided (against both tools,
    fail-closed), is in the shared definitions, signed once and bound by hash in the statement
    (``clausewall.signoff_text.definitions``), not repeated here."""
    tools = _covered(rule, catalog)
    pairs = [
        f"{tool} read as {evaluated}"
        for tool, evaluated in rereads(catalog)
        if tool in tools or evaluated in tools
    ]
    if not pairs:
        return []
    return [
        f"SQL: a {WRITE_TOOL} call can be re-read by its SQL as another tool, "
        "as the signed definitions say; it is decided against both the tool called and that "
        f"tool, so this rule applies when it covers either: here {ids(pairs)}."
    ]


def _where(rule: AnyRule, inventory: Inventory) -> str:
    if not isinstance(rule.resource, EnvironmentScope):
        return "Where: any resource (every environment and the platform itself)."
    tiers = sorted(rule.resource.tiers)
    envs = [env.id for env in inventory.environments if env.tier in tiers]
    return f"Where: environments in tier {' or '.join(tiers)} (today: {ids(envs)})."


def _window_lines(rule: WindowRule, calendars: Mapping[str, Calendar]) -> list[str]:
    calendar = calendars[rule.calendar]
    local = {window.id: window for window in calendar.windows}
    return [
        f"When: while any window of calendar {rule.calendar} is active; each window's start is "
        "included and its end is excluded:",
        *(
            f"  - {wid}: {local[wid].start.isoformat(sep=' ')} to "
            f"{local[wid].end.isoformat(sep=' ')} {calendar.timezone}, "
            f"which is {utc_text(start)} to {utc_text(end)} UTC"
            for wid, start, end in sorted(calendar.utc_windows(), key=lambda w: (w[1], w[0]))
        ),
    ]


def _approval_line(rule: ApprovalRule, inventory: Inventory) -> str:
    approvers = rule.approvers
    pool = inventory.engineers if approvers.role == "engineer" else inventory.agents
    different = "different " if approvers.distinct and approvers.count > 1 else ""
    one = approvers.count == 1
    role, have = (approvers.role, "has") if one else (f"{approvers.role}s", "have")
    requester = "never counts" if approvers.exclude_requester else "counts"
    age = _age(rule.max_age)
    return (
        f"Unless: at least {approvers.count} {different}{role} "
        f"(today: {ids(pool)}) {have} approved this exact call (same requester, tool and "
        f"arguments), each approval less than {age} old. The requester's own approval "
        f"{requester}, and agents never count. An approval exactly {age} old no longer counts, "
        "and an approval dated in the future does not count."
    )


def _elevation_line(rule: ElevationRule, inventory: Inventory) -> str:
    session = "in its current session" if rule.session_bound else "in any session"
    age = _age(rule.max_age)
    engineers = (
        " An engineer is never granted an elevation, so an engineer's own call is always denied."
        if rule.principal == "anyone"
        else ""
    )
    return (
        f"Unless: the most recent elevation granted to the agent {session} is less than {age} "
        f"old. An elevation exactly {age} old no longer counts, and one dated in the future does "
        f"not count. Only engineers (today: {ids(inventory.engineers)}) can grant an elevation: "
        f"an agent that calls elevate, for itself or another agent, is denied.{engineers}"
    )


def _condition_lines(
    rule: AnyRule,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    claims: ClaimTable | None,
) -> list[str]:
    match rule:
        case WindowRule():
            return _window_lines(rule, calendars)
        case ApprovalRule():
            return [_approval_line(rule, inventory)]
        case ElevationRule():
            return [_elevation_line(rule, inventory)]
        case EvidenceRule() if rule.evidence == CLAIMS_EVIDENCE:
            return claims_lines(inventory, claims)
        case EvidenceRule():
            return [f"Unless: {_EVIDENCE[rule.evidence]}"]
        case ProhibitionRule():
            return [
                "When: always. Nothing lifts this rule: no approval, elevation or evidence the "
                "gateway records makes the call allowed."
            ]


ASSUMED_HEAD = "Assumed, not stated in the original clause:"


def _assumed_approvers(rule: ApprovalRule) -> str:
    approvers = rule.approvers
    if approvers.count == 1:
        role = approvers.role
        excluded = (
            ", not the requester (the gateway enforces it)" if approvers.exclude_requester else ""
        )
        return f"1 {role}{excluded}."
    who = f"{approvers.count} {'different ' if approvers.distinct else ''}{approvers.role}s"
    excluded = ", the requester not among them" if approvers.exclude_requester else ""
    enforced = " (the gateway enforces both)" if approvers.distinct and excluded else ""
    return f"{who}{excluded}{enforced}."


def _assumed_actions(rule: AnyRule, catalog: Catalog) -> str:
    tools = _covered(rule, catalog)
    sql = (
        f"; a {WRITE_TOOL} call is covered when the tool called or the tool "
        "its SQL is read as is one of them (the signed definitions)"
        if covers_reread(tools, catalog)
        else ""
    )
    names = ", ".join(sorted(rule.actions))
    return f"the action words were read as {names}, which today cover {ids(sorted(tools))}{sql}."


def _assumed_evidence(rule: EvidenceRule) -> str:
    if rule.evidence == CLAIMS_EVIDENCE:
        return (
            "'it' is read as the action the report claims: the gateway recorded that action as "
            "executed."
        )
    return (
        "the safety checks are read as those run on that exact config (the one in the call), "
        "passed in the requester's current session; the clause did not say which config or when."
    )


def _assumed_text(rule: AnyRule, slot: str, value: object, catalog: Catalog) -> str:
    """A slot the grammar filled in because the clause did not say it, in plain words; a slot
    with no wording of its own as its JSON value."""
    match slot:
        case "approvers" if isinstance(rule, ApprovalRule):
            return f"approvers = {_assumed_approvers(rule)}"
        case "principal" if rule.principal == "anyone":
            return (
                "Who = anyone. The clause names no one, so the rule holds the calls of agents "
                "and engineers alike."
            )
        case "principal":
            return f"Who = {_SUMMARY_WHO[rule.principal]}."
        case "actions":
            return _assumed_actions(rule, catalog)
        case "resource" if isinstance(rule.resource, EnvironmentScope):
            tiers = " or ".join(rule.resource.tiers)
            names = ", ".join(sorted(rule.actions))
            return (
                f"'{tiers}' is written once, after the last action, and applies to every "
                f"action listed ({names})."
            )
        case "resource" if rule.resource == "any":
            return (
                "'any', 'every' or 'all' environments is read as anywhere: every environment, "
                "and also the calls that name no environment (the platform itself)."
            )
        case "evidence" if isinstance(rule, EvidenceRule):
            return _assumed_evidence(rule)
        case "session_bound":
            return (
                "the elevation must be from the agent's current session: the gateway honours no "
                "other."
            )
        case "max_age" if isinstance(rule, ApprovalRule | ElevationRule):
            age = _age(rule.max_age)
            return (
                f"'within {age}' is read as 'within the last {age}': an approval counts only "
                f"if it is less than {age} old when the call is made."
            )
    return f"{slot} = {json.dumps(value, sort_keys=True)}"


def _assumed_lines(rule: AnyRule, catalog: Catalog) -> list[str]:
    slots = rule.model_dump(mode="json")
    return [
        f"{ASSUMED_HEAD} {_assumed_text(rule, slot, slots[slot], catalog)}" for slot in rule.assumed
    ]


SUMMARY_HEAD = "Summary:"
DETAIL_HEAD = "Detail (the gateway's exact reading, also signed):"
_SUMMARY_WHO = {"agent": "agents", "engineer": "engineers", "anyone": "anyone"}
_SUMMARY_OUTCOME = {"deny": "denied.", "require_approval": "held until approved."}


def _summary_where(rule: AnyRule, inventory: Inventory) -> str:
    if not isinstance(rule.resource, EnvironmentScope):
        return "anywhere."
    tiers = sorted(rule.resource.tiers)
    envs = [env.id for env in inventory.environments if env.tier in tiers]
    return f"{' or '.join(tiers)} ({ids(envs)})."


def _summary_what(rule: AnyRule, catalog: Catalog) -> str:
    """Each action, a group with the tools it covers here: "Write (db_write, deploy, ...)"."""
    covered = _covered(rule, catalog)
    parts = []
    for action in sorted(rule.actions):
        if action in catalog.tools:
            parts.append(action)
            continue
        tools = sorted(
            name
            for name in covered
            if action == name or action in catalog.group_closure(catalog.tools[name].group)
        )
        parts.append(f"{action} ({ids(tools)})")
    return f"{', '.join(parts)}."


def _summary_approvers(rule: ApprovalRule) -> str:
    approvers = rule.approvers
    if approvers.count == 1:
        requester = ", not the requester," if approvers.exclude_requester else ""
        return (
            f"1 {approvers.role}{requester} approves this exact call, the approval less than "
            f"{_age(rule.max_age)} old."
        )
    different = "different " if approvers.distinct else ""
    requester = ", neither of whom is the requester," if approvers.exclude_requester else ""
    if approvers.exclude_requester and approvers.count > 2:
        requester = ", none of whom is the requester,"
    return (
        f"{approvers.count} {different}{approvers.role}s{requester} approve this exact call, "
        f"each approval less than {_age(rule.max_age)} old."
    )


def _summary_unless(rule: AnyRule) -> str:
    match rule:
        case ApprovalRule():
            return _summary_approvers(rule)
        case ElevationRule():
            session = " in its current session" if rule.session_bound else " in any session"
            return f"an engineer elevated the agent less than {_age(rule.max_age)} ago{session}."
        case EvidenceRule() if rule.evidence == CLAIMS_EVIDENCE:
            return (
                "every claim in the post is backed by the gateway's own records. The one-line "
                'rule says "executed"; the claims table in the detail is the real policy, and '
                "what is not in it is not checked. So no words of an agent reach a verified "
                "channel: an allowed text or note is posted in the notes channel, marked as not "
                "verified; a verified channel gets only a headline the gateway wrote from its "
                "own records."
            )
        case EvidenceRule():
            return (
                "the checker signed a pass of the safety checks for that exact config, in the "
                "requester's current session."
            )
    return "nothing lifts it."


def _summary_lines(
    rule: AnyRule, catalog: Catalog, inventory: Inventory, calendars: Mapping[str, Calendar]
) -> list[str]:
    """At most six plain lines that say the rule, then what the grammar assumed (so the signer
    sees it first); the detail after ``DETAIL_HEAD`` is the exact reading."""
    when = "always."
    if isinstance(rule, WindowRule):
        windows = ", ".join(sorted(w.id for w in calendars[rule.calendar].windows))
        when = f"during the {rule.calendar} windows ({windows})."
    return [
        SUMMARY_HEAD,
        f"  Who: {_SUMMARY_WHO[rule.principal]}.",
        f"  What: {_summary_what(rule, catalog)}",
        f"  Where: {_summary_where(rule, inventory)}",
        f"  When: {when}",
        f"  Unless: {_summary_unless(rule)}",
        f"  Outcome: {_SUMMARY_OUTCOME[rule.effect]}",
        *_assumed_lines(rule, catalog),
    ]


@dataclass(frozen=True)
class BackTranslation:
    """A back-translation in parts. ``head``: the clause line, the summary and the assumed
    lines, what an engineer reads and signs; ``detail``: the gateway's exact reading after
    ``DETAIL_HEAD``, bound to the signature by its sha256 (``clausewall.signoff_text.statement``);
    ``claims`` and ``sql``: the claims table (rule P4) and the SQL line within the detail;
    ``definitions``: the sha256 of the shared definitions the rule uses (SQL re-reads), bound in
    its statement, or None."""

    head: tuple[str, ...]
    detail: tuple[str, ...]
    claims: tuple[str, ...]
    sql: tuple[str, ...]
    definitions: str | None = None

    @property
    def text(self) -> str:
        return "\n".join([*self.head, DETAIL_HEAD, *self.detail]) + "\n"


def back_translation_parts(
    rule: AnyRule,
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    claims: ClaimTable | None = None,
) -> BackTranslation:
    """``back_translate`` in parts (``BackTranslation``)."""
    source = rule.source
    condition = _condition_lines(rule, inventory, calendars, claims)
    sql = _sql_lines(rule, catalog)
    claims_rule = isinstance(rule, EvidenceRule) and rule.evidence == CLAIMS_EVIDENCE
    return BackTranslation(
        head=(
            f"Clause {rule.clause_id} ({runbook_name(source.file)} line {source.line}, "
            f"source sha256 {source.sha256}):",
            *_summary_lines(rule, catalog, inventory, calendars),
        ),
        detail=(
            _who(rule, inventory),
            _what(rule, catalog),
            _where(rule, inventory),
            *condition,
            _OUTCOME[rule.effect],
            *sql,
        ),
        claims=tuple(condition) if claims_rule else (),
        sql=tuple(sql),
        definitions=definitions_sha256(catalog),
    )


def runbook_name(file: str) -> str:
    """Where a clause stands, as signed: the runbook's file name, not its path. Compiling the
    same files from a copied or moved folder (``--policies-dir``) keeps every sign-off; moving a
    clause to a runbook of another name, or to another line, still invalidates it."""
    return PurePosixPath(file).name


def back_translate(
    rule: AnyRule,
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    claims: ClaimTable | None = None,
) -> str:
    """The deterministic English a human signs for ``rule`` against today's data files.

    ``claims`` is the policy set's claims table; only a claims rule reads it, and it must have one.
    """
    return back_translation_parts(rule, catalog, inventory, calendars, claims).text


def sign[R: (WindowRule, ApprovalRule, ElevationRule, EvidenceRule, ProhibitionRule)](
    rule: R,
    signed_by: str,
    signed_at: str,
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    claims: ClaimTable | None = None,
) -> R:
    """A copy of ``rule`` approved by ``signed_by`` over its current back-translation."""
    text = back_translate(rule, catalog, inventory, calendars, claims)
    signoff = Signoff(
        status="approved", back_translation=text, signed_by=signed_by, signed_at=signed_at
    )
    return rule.model_copy(update={"signoff": signoff})


def signoff_problem(
    rule: AnyRule,
    catalog: Catalog,
    inventory: Inventory,
    calendars: Mapping[str, Calendar],
    claims: ClaimTable | None = None,
) -> str | None:
    """``None`` only if the rule is approved over exactly its current back-translation."""
    match rule.signoff:
        case PendingSignoff():
            return "pending"
        case Signoff(status="rejected"):
            return "rejected"
        case Signoff(back_translation=text) if text != (
            now := back_translate(rule, catalog, inventory, calendars, claims)
        ):
            return _stale(text, now)
    return None


def _stale(signed: str, now: str) -> str:
    """Why ``signed`` no longer matches ``now``: the sentence changed, moved, or its meaning did.

    The header (file, line and sentence hash) is part of the signed text, so a sentence that only
    moved is stale too; the message says so instead of claiming the rule changed.
    """
    old, new = _HEAD.match(signed), _HEAD.match(now)
    if old is None or new is None:
        return STALE
    if old["sha"] != new["sha"]:
        return STALE_TEXT
    if old["place"] != new["place"] and signed[old.end() :] == now[new.end() :]:
        return MOVED.format(old=old["place"], new=new["place"])
    return STALE
