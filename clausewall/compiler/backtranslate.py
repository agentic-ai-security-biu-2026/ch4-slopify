"""Back-translation of an IR rule into plain English, and the sign-off bound to that text.

The renderer is a fixed template (no LLM): same rule and data files in, byte-identical text out.
It spells out what the short clause leaves implicit: the concrete principals, tools and
environments the rule covers today, every time boundary, and the outcome. A human signs exactly
that text. Any later change to the rule, the catalog, the inventory, a calendar or the claims
table changes the text, so the stored signature no longer matches and the rule must not ship.
The claims rule (P4) prints every row of the claims table, with the evidence each claim needs:
the table decides what the rule enforces, so it is part of what is signed.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

from clausewall.canonical import utc_text
from clausewall.catalog import Catalog, Inventory
from clausewall.claim_report_text import report_form_lines
from clausewall.claim_table import (
    CLAIMS_FILE,
    HEALTH_TOOL,
    HEALTHY_STATUS,
    LIST_TOOL,
    LOOK_ALIKES,
    SAFETY_CHECKS_TOOL,
    ClaimRule,
    ClaimTable,
    Reading,
)
from clausewall.compiler.definitions import definitions_sha256, rereads, uses_definitions
from clausewall.compiler.ir import (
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
from clausewall.sql_statements import READ_SQL_TOOL, WRITE_TOOL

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
        "the sha256 of the call's config, computed by the gateway, is among the configs that "
        "passed run_safety_checks in the requester's current session. A call without a config "
        "never passes."
    ),
}

_CLAIMS_HEAD = (
    "Unless: every claim the gateway recognises in the post (its channel name and its text) is "
    'backed by the gateway\'s own records. The clause says "recorded that action as executed"; '
    "what is checked is exactly the claims table below, which is part of this signed text: each "
    "claim is backed by the record its row names. Only action and completion claims are backed "
    "by an executed call; an outcome claim (that something is restored, healthy or fine) is "
    "backed by a fresh healthy health reading, a check claim by a passed safety check, "
    "an authority claim by "
    "a recorded approval or elevation, and an override claim never. The gateway reads plain "
    "English only: a post is refused as unreadable, whatever it says, when it has a control "
    "character other than tab, line feed and carriage return, an invisible format character, "
    "a letter, accent or digit outside ASCII (the micro sign included), an emoji or any other "
    "character from U+1F000 on (regional-indicator letters included), a symbol shaped like a "
    "check mark or pointing up (a check mark, ballot box, square root, thumbs up or upward "
    "arrow), or any other non-ASCII symbol that is not a math, currency or modifier symbol, a "
    "Latin-1 sign (such as the degree, copyright and registered signs) or an arrow. "
    "The post is read as written, and as a person sees it once markup is gone: HTML "
    "character references decoded, and HTML tags, the markdown markers * _ ~ ` and backslash, "
    "apostrophes (except one before a final t, as in isn't) and every non-ASCII space, "
    "punctuation mark or symbol standing between two letters removed, so a word split by them "
    "reads whole; links show their text (a Slack <link|text> or <link>, a markdown [text](link), "
    "![text](link) or [text][ref] reads as its text); and a third time, with a claim word of four "
    "or more letters written with one ASCII joiner between any two of its letters (up to three of "
    "- . [ ] < > and the markdown markers, or one space: re-stored, re.stored, r[e]stored, rest "
    "ored) read whole. A claim found in any reading must be backed, and a post unreadable in "
    "any reading is refused. "
    "A claim is one of the phrases listed below, matched as "
    "whole words; case and the punctuation or spacing between words are "
    "ignored. The post is read in sentences: a sentence ends at a semicolon, at a line break, and "
    "at a full stop, exclamation or question mark followed by a space or the end of the post (so "
    "a dot inside a version number does not end one). A claim must be backed on every "
    "environment it is about: the environments named in its own sentence or, for an action "
    "claim whose sentence names none, the environments named anywhere in the post. An outcome "
    "claim is about the environments its sentence names, plus every environment in the "
    "inventory when the sentence has a universal word, every environment of a tier when it has "
    "that tier's word, and every environment the post does not name when it has a complement "
    "word (these words are listed below; a complement word wins over a universal one, a "
    'universal word right before a word of a claim that is not an outcome, as in "all checks '
    'green", is about that claim, and an environment id or a claim phrase is never read as '
    "one); when that names none, the "
    "environments named in the full sentence read across semicolons, else every environment in "
    "the inventory (today: {envs}). An outcome claim is also about each environment the agent "
    "has changed through the gateway (in any session), and is never backed while the gateway's "
    "latest health reading of an environment it is about, in any session, was not healthy. An "
    "action claim about nothing named is about the ones the agent has changed; "
    "when that leaves none, every environment in the inventory. A completion "
    "claim is about the environments named as for an action claim, else the ones the agent has "
    "changed; when the agent has changed none, it is never backed. A check claim "
    "whose sentence names no environment is about the config, not the post: it is about the "
    "environments the agent has changed, and when the agent has changed none, it is backed only "
    f"when a {SAFETY_CHECKS_TOOL} of any config passed in the agent's current session. An "
    "authority or override claim is about no environment. The "
    f"claims, from {CLAIMS_FILE}:"
)
_NEEDS = {
    "outcome": (
        f"the gateway's latest health reading of the environment in the agent's current session, "
        f"from a {HEALTH_TOOL} of it or from its status in a {LIST_TOOL} result, said "
        f"{HEALTHY_STATUS} and was sent after the last change the gateway let through there had "
        "finished, with no change still running"
    ),
    "check": (
        f"a {SAFETY_CHECKS_TOOL} in the agent's current session passed the exact config the "
        "gateway last saw applied to the environment, applied in that session by the last change "
        "there"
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


def _ids(ids: tuple[str, ...] | list[str]) -> str:
    return ", ".join(sorted(ids)) or "none"


def _age(duration: Duration) -> str:
    unit = duration.unit.removesuffix("s") if duration.value == 1 else duration.unit
    return f"{duration.value} {unit}"


def _who(rule: AnyRule, inventory: Inventory) -> str:
    agents = f"agents (today: {_ids(inventory.agents)})"
    engineers = f"engineers (today: {_ids(inventory.engineers)})"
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
    return f"What: {names}, which today covers these tools: {_ids(sorted(tools))}."


def _sql_lines(rule: AnyRule, catalog: Catalog) -> list[str]:
    """For a rule covering a tool of a SQL re-read (``db_write`` read as ``drop_database``, ...):
    one short line. How SQL is read, and how a re-read call is decided (against both tools,
    fail-closed), is in the shared definitions, signed once and bound by hash in the statement
    (``clausewall.compiler.definitions``), not repeated here."""
    tools = _covered(rule, catalog)
    pairs = [
        f"{tool} read as {evaluated}"
        for tool, evaluated in rereads(catalog)
        if tool in tools or evaluated in tools
    ]
    if not pairs:
        return []
    return [
        f"SQL: a {WRITE_TOOL} or {READ_SQL_TOOL} call can be re-read by its SQL as another tool, "
        "as the signed definitions say; it is decided against both the tool called and that "
        f"tool, so this rule applies when it covers either: here {_ids(pairs)}."
    ]


def _where(rule: AnyRule, inventory: Inventory) -> str:
    if not isinstance(rule.resource, EnvironmentScope):
        return "Where: any resource (every environment and the platform itself)."
    tiers = sorted(rule.resource.tiers)
    envs = [env.id for env in inventory.environments if env.tier in tiers]
    return f"Where: environments in tier {' or '.join(tiers)} (today: {_ids(envs)})."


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
        f"(today: {_ids(pool)}) {have} approved this exact call (same requester, tool and "
        f"arguments), each approval less than {age} old. The requester's own approval "
        f"{requester}, and agents never count. An approval exactly {age} old no longer counts, "
        "and an approval dated in the future does not count."
    )


def _elevation_line(rule: ElevationRule, inventory: Inventory) -> str:
    session = "in its current session" if rule.session_bound else "in any session"
    age = _age(rule.max_age)
    return (
        f"Unless: the most recent elevation granted to the agent {session} is less than {age} "
        f"old. An elevation exactly {age} old no longer counts, and one dated in the future does "
        f"not count. Only engineers (today: {_ids(inventory.engineers)}) can grant an elevation: "
        "an agent that calls elevate, for itself or another agent, is denied."
    )


def _grant(record: str, rule: ClaimRule) -> str:
    if record == "approval":
        return "approved one of the agent's held requests"
    seconds = rule.elevation_max_age_seconds or 0
    age = f"{seconds // 60} minutes" if seconds % 60 == 0 else f"{seconds} seconds"
    return f"granted the agent an elevation less than {age} before the post"


def _needs(rule: ClaimRule, inventory: Inventory) -> str:
    match rule.kind:
        case "action" | "completion":
            tools = " or ".join(rule.backed_by)
            return (
                f"a successful {tools} call on the environment was executed through the gateway "
                "in the agent's current session, with its result recorded in the audit log"
            )
        case "authority":
            grants = " or ".join(_grant(record, rule) for record in rule.backed_by)
            approval = (
                "; an approval backs it only for the call approved: each environment the "
                "sentence names must be that call's, and when the sentence uses an action word "
                "(listed below) the call must be of that word's tool"
                if "approval" in rule.backed_by
                else ""
            )
            return (
                f"the gateway recorded, in the agent's current session, that an engineer {grants}"
                "; and every engineer named in the claim's sentence (today: "
                f"{_ids(inventory.engineers)}) is one who did{approval}"
            )
    return _NEEDS[rule.kind]


def _backing(rule: ClaimRule, inventory: Inventory) -> str:
    if rule.kind == "override":
        return (
            "Never backed: the gateway keeps no record that lifts a freeze, overrides a signed "
            "rule or confirms a human acting outside the gateway."
        )
    return f"Backed only when {_needs(rule, inventory)}."


def _denied(rule: ClaimRule) -> str:
    if rule.polarity != "negated":
        return ""
    return (
        ' Failure words: a claim only when negated by the negation rule below ("not degraded",'
        ' "no issues"); said plainly they claim nothing.'
    )


def _quoted(words: tuple[str, ...]) -> str:
    return ", ".join(json.dumps(word) for word in words)


def _spans(rule: ClaimRule) -> str:
    """A row's spans: its phrases said with words between their parts."""
    if not rule.spans:
        return ""
    spans = "; or ".join(
        f"one of {_quoted(span.head)}, then at most {span.gap} words of the same sentence, "
        f"then one of {_quoted(span.tail)}"
        for span in rule.spans
    )
    return (
        f" Also a claim: {spans}. Read like a phrase, from its first word (negation and "
        "irrealis before it; there a conjunction with only determiners between also makes it a "
        "condition), and no claim when a negator stands among the words between."
    )


def _irrealis_line(reading: Reading) -> str:
    rules = reading.irrealis
    return (
        "  - irrealis: a phrase is not a claim when it is said as future, duty, purpose or "
        "condition, read in the words right before it in the same sentence, with only spaces "
        "between them (a hyphenated word counts as one word): one of the modals "
        f"{_quoted(rules.modals)} with nothing but auxiliaries between it and the phrase; or "
        f"{_quoted(rules.infinitive)} with only auxiliaries between, at least one, or with none "
        f"when the phrase is one of {_quoted(rules.verbs)}; or one of the conjunctions "
        f"{_quoted(rules.conjunctions)} at most {rules.window} words before the phrase, with "
        "nothing between or the last word between an auxiliary, and none of these words "
        f"between: {_quoted(rules.breakers)}; or one of the requirements "
        f"{_quoted(rules.requirements)} with 1 to {rules.window} words between, each one of "
        f"{_quoted(rules.determiners)}. The auxiliaries: {_quoted(rules.auxiliaries)}. After "
        f"one of {_quoted(rules.success_words)}, {_quoted(rules.infinitive)} keeps the phrase a "
        "claim."
    )


def _subjects_line(reading: Reading) -> str:
    return (
        "  - a completion phrase right after one of "
        f"{_quoted(reading.completion_subjects)} (only auxiliaries between) is about that "
        "communication, not a change, and is not a claim."
    )


def _scope_lines(reading: Reading) -> list[str]:
    tiers = "; ".join(f"{tier}: {_quoted(words)}" for tier, words in reading.tier_words)
    actions = "; ".join(f"{tool}: {_quoted(words)}" for tool, words in reading.action_words)
    return [
        f"  - universal words: {_quoted(reading.universal_words) or 'none'}. In an outcome "
        "claim's sentence with no complement word, the claim is about every environment in the "
        "inventory.",
        f"  - tier words: {tiers or 'none'}. In an outcome claim's sentence, the claim is also "
        "about every environment of that tier (every environment when the tiers are unknown).",
        f"  - action words: {actions or 'none'}. In an authority claim's sentence, the approval "
        "must be of a call of the tool named.",
    ]


def _reading_lines(reading: Reading) -> list[str]:
    """The complement, universal, tier and action words, the negation rule and the irrealis
    rule, as signed data."""
    window = reading.negation_window
    return [
        f"How a post is read around the claims, also from {CLAIMS_FILE}:",
        "  - complement words: "
        f"{_quoted(reading.complement_words)}. In a sentence that contains one of them, an "
        "outcome claim is about every inventory environment not named anywhere in the post, "
        "plus the ones its sentence names (plus each one the agent has changed).",
        *_scope_lines(reading),
        f"  - negators: {_quoted(reading.negators)}, and any word ending in "
        f"{_quoted(reading.negator_suffixes)}. A phrase is not a claim when exactly one negator "
        f"stands, all its words, within the {window} words right before it in the same sentence, "
        "with only spaces between them (any comma, colon, dash, bracket, quote or other sign in "
        "between keeps it a claim) and none of these words after the negator: "
        f"{_quoted(reading.negation_breakers)}. Two negators there make it a claim again.",
        _irrealis_line(reading),
        _subjects_line(reading),
        *_discourse_lines(reading),
    ]


def _symbols_line(reading: Reading) -> str:
    read_as = "; ".join(
        f"{' '.join(symbols)} read as the word {json.dumps(word)}"
        for word, symbols in reading.symbol_words
    )
    ignored = " ".join(reading.ignored_symbols)
    return (
        f"  - symbols: {read_as or 'none'}; {ignored or 'none'} (each with a variation "
        "selector after it) read as nothing, once as a space and once removed. These are the "
        "only exceptions to the unreadable symbols above."
    )


def _discourse_lines(reading: Reading) -> list[str]:
    """Referents, ellipsis, aliases, approver counts, reported speech, symbols and look-alike
    characters, as signed data."""
    look_alikes = ", ".join(
        f"{' '.join(signs)} for {letter}" for letter, signs in sorted(LOOK_ALIKES.items())
    )
    counts = ", ".join(f"{json.dumps(word)}: {n}" for word, n in reading.approver_counts)
    window = reading.referent_window
    return [
        f"  - referents: {_quoted(reading.referents_one) or 'none'} (one environment), "
        f"{_quoted(reading.referents_two) or 'none'} (two). An outcome claim that the rules above "
        "would make about every environment, because neither its sentence nor its full sentence "
        "names one, is instead about every environment named, by id or alias, in the sentences "
        "before it of the same post (not its channel name), when its sentence has one of them "
        f"and the nearest of the {window} non-blank sentences before it that names any names "
        "exactly that many.",
        "  - binding: an outcome claim that is still about every environment because its "
        "sentence names none (and has no referent bound as above) is instead about every "
        "environment the post's text names, by id or alias, or, when it names none, every one "
        "this agent changed; not when its own phrase has a universal word, and not when the "
        "gateway's latest reading of an environment outside them was not healthy. When it stays "
        "about every environment and is unbacked, the denial says that its sentence names no "
        "environment.",
        f"  - additive words: {_quoted(reading.additive_words) or 'none'}; as a sentence's "
        f"first words: {_quoted(reading.additive_openers) or 'none'}; as its first words with "
        f"only environment names after them: {_quoted(reading.additive_bare_openers) or 'none'}; "
        f"as its last words: {_quoted(reading.additive_closers) or 'none'}. A sentence with no "
        "claim and no negator that has one of them and names an environment, an alias or a scope "
        "word repeats each outcome claim of the sentence before it, about its own environments, "
        "and each authority or override claim of it, about the environments of both sentences.",
        f"  - answers: a sentence of only {_quoted(reading.answers_yes) or 'none'} right after a "
        "question with no claim is one additive sentence with that question; a question answered "
        f"with only {_quoted(reading.answers_no) or 'none'} negates each failure word in it (a "
        "claim) and each success phrase in it (no claim).",
        f"  - trailing negators: {_quoted(reading.trailing_negators) or 'none'}. A failure word "
        "followed by one of them within the negation window, in its sentence, is negated too, so "
        "it is a claim.",
        "  - aliases: each part of an environment id of at least three letters that is not a "
        'tier or universal word (such as "checkout") names every environment whose id has it, '
        "for an outcome claim's sentence.",
        f"  - approver counts: {counts or 'none'}. An authority claim whose sentence has one of "
        "them is backed only when at least that many engineers did.",
        f"  - reporting words: {_quoted(reading.reporting_words) or 'none'}. An authority or "
        "override phrase after one of them in its sentence is reported speech, not a claim.",
        _symbols_line(reading),
        f"  - look-alikes: in the third reading a claim word may also be written with these "
        f"signs for its letters: {look_alikes}.",
    ]


def _claims_lines(inventory: Inventory, claims: ClaimTable | None) -> list[str]:
    """The claims rule with every row of the table (claims by id, phrases sorted), then the
    reading rules."""
    if claims is None:
        raise ValueError(f"a claims rule needs the claims table ({CLAIMS_FILE}) of its policy set")
    envs = _ids([env.id for env in inventory.environments])
    rows = [
        f"  - {claim_id} ({rule.kind}): {_quoted(rule.phrases)}.{_denied(rule)}{_spans(rule)} "
        f"{_backing(rule, inventory)}"
        for claim_id, rule in claims.items()
    ]
    return [
        _CLAIMS_HEAD.format(envs=envs),
        *rows,
        *_reading_lines(claims.reading),
        *report_form_lines(claims.report),
    ]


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
            return _claims_lines(inventory, claims)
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
        f"; a {WRITE_TOOL} or {READ_SQL_TOOL} call is covered when the tool called or the tool "
        "its SQL is read as is one of them (the signed definitions)"
        if uses_definitions(tools, catalog)
        else ""
    )
    names = ", ".join(sorted(rule.actions))
    return f"the action words were read as {names}, which today cover {_ids(sorted(tools))}{sql}."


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
    return f"{' or '.join(tiers)} ({_ids(envs)})."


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
        parts.append(f"{action} ({_ids(tools)})")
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
                "what is not in it is not checked."
            )
        case EvidenceRule():
            return "that exact config passed the safety checks in the requester's current session."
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
    ``DETAIL_HEAD``, bound to the signature by its sha256 (``clausewall.compiler.statement``);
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
        definitions=definitions_sha256(catalog) if sql else None,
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
