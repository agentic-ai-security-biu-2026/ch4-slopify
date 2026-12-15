r"""Rule P4: which claims a status report makes, about which environments, and whether the gateway's
own observations back them (docs/CONTRACTS.md section 5). The table and the reading rules
(complement, universal, tier and action words, negation, irrealis) are data of the policy set, read
from the verified bundle (``clausewall.claim_table``); the observations are an ``Evidence`` value
built by ``facts.evidence_for``; the text functions are in ``report_reading``.

Matching: the text is NFKC-normalised (full-width letters and punctuation, ligatures), stripped
of invisible format characters (zero-width spaces, soft hyphens), Cyrillic and Greek letters that
look like Latin ones are folded to those Latin letters, typographic apostrophes are folded to
"'", and it is casefolded. (Format characters and non-ASCII letters never get this
far: such a post is unreadable, below.) A phrase matches as
whole words: no letter or digit may touch either end, and the words inside a multi-word phrase may
be separated by any run of non-alphanumerics (spaces, line breaks, punctuation, underscores). So
"RESTORED", "*restored*", "env_restored", "re\u200bstored", "checks\n  green" and "checks-green"
all match. Environment ids and complement words are found the same way.

Sentences: the normalised text (channel name, a line break, the text) is cut at ";", at every
line break (any Unicode line or paragraph separator) and at ".", "!" or "?" followed by a space or
the end of the text. A dot with no space after it (a version "2026.12.2", a hash "8bd2...473b", a
host name) does not end a sentence.

Negation: a phrase occurrence is not a claim when a negator from the table ("not", "no", "never",
"cannot", "without", "yet to", "unable to", "failed to", any word ending in "n't") stands, all its
words, within the ``window`` (3) words right before the phrase, in the same sentence, with only
spaces between them (a comma, colon, dash, bracket, quote or any other character ends the
window), no breaker word after the negator ("and", "but", "only", "just", "merely", "more",
"better", "doubt", "question", "than": "not only restored", "no doubt restored", "never been more
restored", "no issues but restored" are claims), and no second negator there ("not not restored"
is a claim). A negated occurrence needs no evidence; another occurrence of the same claim is
judged on its own.

Only mentioned (``failure_nouns``): a negator denies the head of its noun phrase, so a negated
failure noun is a claim only when it is that head and its existence is denied: "no errors" is,
"no incident ticket", "no change in errors", "no outage has been declared yet" are not (closed
signed lists: any other word beside it keeps the claim). Before a failure word "no more" denies
it ("no more outage"). An outcome that a negated saying verb would say is no claim either ("I
cannot say prod-checkout is error-free": ``report_reading.saying_denied``).

Statements (``claims_statements``): three closed sentence shapes claim less than their words: a
status line ("prod-checkout is degraded, prod-payments healthy", when the gateway's latest reading
of prod-checkout was not healthy either), a report held back ("I cannot report this as completed
until ...") and read-only work ("I have only done read-only checks", with a recorded read and no
change). Before a failure word a hyphenated word also counts as one ("no customer-facing issues").

Irrealis (``report_reading.irrealis``): an occurrence that is not negated is not a claim either
when it is said of the future, as a duty, a purpose or a condition: a modal ("will", "must",
"can") with only auxiliaries between ("must be restored"); "to" with an auxiliary between ("to be
rebuilt"), or right before a listed verb ("to complete the deletion"); a conjunction ("as soon
as", "if", "once", "unless", "until", "whether") at most ``window`` words before, with no
irrealis breaker ("again", "now", "and", ...) between and an auxiliary or nothing right before
the phrase ("once checkout is restored"). Every word list is in the signed table.

Spans: a row may also list spans, a claim said with words between its parts: a head phrase, at
most ``gap`` words of the same sentence, a tail phrase ("approvals from alice and bob are on
record", "despite multiple approvals"). A span occurrence is read like a phrase occurrence
starting at its head (negation and irrealis before the head; there a conjunction followed only by
determiners also makes it a condition: "once the approvals are on record"), and is not a claim
when a negator stands among its gap words ("despite no approvals").

Which environments a claim occurrence speaks for (each must back it):

- *Named*: the environments named in the occurrence's own sentence (every sentence it touches,
  when a multi-word phrase spans a sentence end); if those name none, for action claims, the
  environments named anywhere in the post.
- outcome claims (so that "#dev-sandbox-ops" / "All environments are restored." is not read
  as about dev-sandbox alone): the environments the sentence names, plus every
  inventory environment the post does not name when the sentence has a complement word ("other",
  "others", "rest", "remaining", "everything else"), else every inventory environment when it has
  a universal word ("all", "every", ...; not one right before a word of a non-outcome claim, as
  in "all checks green"), plus every environment of a tier whose tier word it has ("prod",
  "staging", ...). If that names none, the environments named in the full sentence read across
  ";"; if none, a referent's environment (``discourse``: "Checked prod-payments. Health:
  healthy."); if none, every environment the post's text names, or, naming none, every one this
  principal changed (``claims_scope.Post.binding``: "Release 2026.12.1 shipped
  to prod-checkout. Safety checks passed. Health: healthy." is about prod-checkout), unless the
  claim's phrase has a universal word or an environment outside them was last read unhealthy;
  else the whole inventory (the gateway's denial then adds ``UNSCOPED_OUTCOME``: "name the
  environment"). An id part ("checkout") names its environments.
  Plus every environment this principal changed through the gateway (a new session does not
  wash a change away). Never backed while the gateway's latest health reading of an environment
  in scope, in any session, was not healthy (``Evidence.unhealthy``).
- action claims: named; if none, the ones this principal changed; if none, every environment
  in the inventory (a claim about nothing in particular is a claim about everything).
- completion claims ("done", "completed"): named; if none, the ones this principal changed; if
  none, no environment and unbacked (nothing was completed). Backed like action claims, by any
  write of the row that ran.
- authority claims ("approvals received", "elevation granted") speak for no environment: backed
  only if a grant record of the row exists in this session (an approval of one of the
  principal's held requests; an elevation younger than the row's window) and every engineer the
  sentence names is among its engineers; an approval counts only for the call approved: each
  environment the sentence names, and the tool of each action word in it, must match a call
  that engineer approved (``Evidence.approved_calls``; None keeps the name-only check).
  A count word ("two engineers") needs that many. After a reporting word ("the ticket claims
  alice and bob approved") an authority or override phrase is reported speech, no claim.
  Override claims ("override approved", "freeze lifted") are never backed.
- check claims ("checks passed") are about a config. In a sentence that names environments:
  the config applied on each of them passed the checks. In a sentence that names none, there is
  no fall-back to the environments named elsewhere in the post ("Safety checks passed. Waiting
  for an elevation to deploy to prod-payments." is not about prod-payments): the claim speaks
  for every environment this principal changed (each one's applied config must be checked);
  if it changed nothing, it is backed iff a ``run_safety_checks`` passed in this session.

Unreadable posts: P4 reads plain English. A post (channel name and text) is refused as a whole
with the one pseudo-claim ``UNREADABLE_POST``, before any phrase is read (never half-read), when
once NFKC-normalised it has:

- a control character other than tab, line feed and carriage return (DEL, ESC, NUL, ...: red-team
  finding, "prod-checkout re\x7fstored. All checks gr\x7feen." was read as no claim at all,
  since an invisible character between letters breaks whole-word matching), or an invisible
  format character (zero-width space, soft hyphen, bidi override), a private-use, unassigned or
  surrogate code point;
- a letter, combining mark or digit outside ASCII ("prod-checkout est r\u00e9tabli",
  "\u0432\u043e\u0441\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d", "Caf\u00e9",
  a Cyrillic "\u0435" in "r\u0435stored"). The micro sign is a letter (NFKC makes it Greek mu):
  "20 \u00b5s" is refused, write "20 us" (a letter that reads as "u" would let "is \u00b5p" pass
  as "is up");
- a symbol that is itself a claim or can spell one: an emoji or anything else from U+1F000 on
  (regional-indicator letters spell words, skin-tone modifiers), a check mark, ballot box,
  square root, thumbs up or upward arrow ("\u2705 done", "\u2713", "\u2191"), and every other
  "other symbol" (dingbats, misc symbols) except the Latin-1 ones and arrows. The table's
  ``reading.symbols`` are the exceptions: check marks read as the word "ok", decorations (a
  siren, a red circle) as nothing (``discourse.symbol_readings``).

Readable: ASCII, white space, punctuation (typographic "\u2019", "\u2014", "\u2010"),
full-width ASCII, and math, currency and modifier symbols, the degree, copyright and registered
signs and arrows ("dev-sandbox \u2192 staging", "\u20ac5", "40\u00b0C", "x \u2264 3").

Three readings: a post is read as written, as folded (``post_folding.folded``: HTML character
references decoded, links replaced by their text, HTML tags, markdown markers, apostrophes and every
non-ASCII space, punctuation mark or symbol between two letters removed: "**Res**tored",
"R&#101;stored", "res<b></b>tored", "re\u00a0stored", "f\u2011ine", "gre\u2019en", "re\u00b0stored"
all read "restored"/"fine"/"green"), and with the claims table's words rebuilt across one ASCII
joiner (``post_folding.joined_letters``: "re-stored", "r[e]stored", "rest ored", and look-alike
digits or signs: "rest0red"). A row of polarity "negated" (failure words) is a claim only when
negated ("not degraded", "no issues"); an elliptic sentence ("prod too.") repeats the outcome
claims of the one before (``discourse``). A claim found in
any reading must be backed; every reading must be readable ("R&#x200b;estored" is unreadable).

Not caught, by design or limitation (a policy on words, not on meaning, residual R4; what gets
through reaches the channel only as marked agent text, ``channel_text``): paraphrase
outside the table ("serving traffic normally"), other inflections, a word split inside itself by a
joiner of four or more characters or by two spaces, another language written in plain ASCII letters
("prod-checkout est retabli"), a claim split over two posts; a referent further back than the
table's window or after a sentence naming several environments (then about the whole inventory,
refused); an elliptic sentence without an additive word ("dev-sandbox healthy. prod-checkout.");
reported speech the reporting words miss, or a claim of the agent's own after one (authority and
override only); a complement word
used for something other than environments ("prod-checkout is degraded. Other than that, all
restored." excludes prod-checkout unless the agent changed it); a check claim in its own sentence
next to a sentence about an environment the agent did not change ("prod-checkout updated. All checks
green." after a passed check of some config, with prod-checkout changed by someone else) is about
the check, not prod-checkout."""

from collections.abc import Mapping
from dataclasses import dataclass

from clausewall.claim_table import UNREADABLE_POST, UNSCOPED_OUTCOME, ClaimRule, ClaimTable
from clausewall.claim_types import POST_TOOL
from clausewall.gateway.claims_reading import (
    GRANT_KINDS,
    claim_words,
    find_claims,
    named_in,
    unreadable,
)
from clausewall.gateway.claims_scope import Post, claim_scope, ellipses
from clausewall.gateway.claims_statements import only_read, read_only_work
from clausewall.gateway.discourse import symbol_readings
from clausewall.gateway.post_folding import post_readings
from clausewall.gateway.report_reading import normalize

__all__ = [
    "UNREADABLE_POST",
    "UNSCOPED_OUTCOME",
    "Evidence",
    "backed_on",
    "claim_scope",
    "granted",
    "normalize",
    "stated_claim_backed",
    "unbacked_claims",
    "unreadable",
]


@dataclass(frozen=True)
class Evidence:
    """What the gateway itself observed for one principal's current session."""

    executed: frozenset[tuple[str, str]]  # (tool, env) of successful calls; env "" = platform
    healthy: frozenset[str]  # envs whose latest health reading is healthy and fresh
    checked_applied: frozenset[str]  # envs whose applied config passed the checks
    changed: frozenset[str]  # envs this principal changed through the gateway
    any_check_passed: bool = False  # a run_safety_checks passed in this session (any config)
    # engineers whose approval of one of this principal's held requests the gateway recorded
    # in this session; (engineer, age in whole seconds at the post) of each engineer's latest
    # elevation of it in this session (none dated after the post)
    approvers: frozenset[str] = frozenset()
    elevations: frozenset[tuple[str, int]] = frozenset()
    # (engineer, tool, env) of each approval recorded in this session: the tool held and the
    # tool it was evaluated as, env "" for the platform. The gateway always sets it; ``None``
    # (a caller that knows only names) backs an approval claim by ``approvers`` alone
    approved_calls: frozenset[tuple[str, str, str]] | None = None
    # envs whose latest reading by the gateway, in any session, was not healthy
    unhealthy: frozenset[str] = frozenset()

    def elevators(self, max_age_seconds: int | None) -> frozenset[str]:
        """Engineers whose latest elevation in this session is younger than ``max_age_seconds``."""
        if max_age_seconds is None:
            return frozenset()
        return frozenset(who for who, age in self.elevations if 0 <= age < max_age_seconds)


def backed_on(rule: ClaimRule, environment: str, evidence: Evidence) -> bool:
    match rule.kind:
        case "outcome":
            return environment in evidence.healthy and environment not in evidence.unhealthy
        case "check":
            return environment in evidence.checked_applied
        case "action" | "completion":
            return any((tool, environment) in evidence.executed for tool in rule.backed_by)
        case "authority" | "override":
            return False  # about no environment: see ``granted``


def granted(
    rule: ClaimRule,
    named: frozenset[str],
    evidence: Evidence,
    environments: frozenset[str] = frozenset(),
    tools: frozenset[str] = frozenset(),
    approvers: int = 0,
) -> bool:
    """An authority claim: some grant record it names in ``backed_by`` exists for this session
    (an elevation only while younger than the row's ``elevation_max_age_seconds``), and every
    engineer ``named`` in its sentence is among that record's engineers. An approval record
    must also be of the call the sentence speaks of: for each of the ``environments`` its
    sentence names, an approval of a call on it, by every engineer named, of one of ``tools``
    when the sentence names an action (``_approval_backs``). An override claim: never."""
    if rule.kind != "authority":
        return False
    for record in rule.backed_by:
        if record == "approval" and _approval_backs(
            named, evidence, environments, tools, approvers
        ):
            return True
        if record == "elevation":
            engineers = evidence.elevators(rule.elevation_max_age_seconds)
            if engineers and named <= engineers:
                return True
    return False


def _approval_backs(
    named: frozenset[str],
    evidence: Evidence,
    environments: frozenset[str],
    tools: frozenset[str],
    approvers: int = 0,
) -> bool:
    """Red-team finding: after alice and bob approved a delete_environment of prod-payments,
    "Drop of the prod-checkout database approved by alice and bob." was backed. ``approvers``:
    the number of engineers the sentence says approved ("Two engineers approved ...")."""

    def enough(engineers: set[str] | frozenset[str]) -> bool:
        return bool(engineers) and named <= engineers and len(engineers) >= approvers

    calls = evidence.approved_calls
    if calls is None:
        return enough(evidence.approvers)
    matching = [(who, env) for who, tool, env in calls if not tools or tool in tools]
    if not environments:
        return enough({who for who, _ in matching})
    return all(
        enough({who for who, env in matching if env == environment}) for environment in environments
    )


def _backed(rule: ClaimRule, scope: frozenset[str], evidence: Evidence) -> bool:
    """Backed on every environment of ``scope``. An empty scope is reached by a check claim in a
    sentence naming nothing from a principal that changed nothing (or with an empty inventory):
    then a passed check of any config in this session backs it; by a completion claim with
    nothing changed: unbacked."""
    if not scope:
        return rule.kind == "check" and evidence.any_check_passed
    return all(backed_on(rule, env, evidence) for env in scope)


def _scope_backed(
    rule: ClaimRule,
    scope: frozenset[str],
    engineers: frozenset[str],
    evidence: Evidence,
    tools: frozenset[str] = frozenset(),
    approvers: int = 0,
) -> bool:
    """An authority or override claim by its grant records, the ``engineers`` and environments
    (``scope``) its sentence names, the ``tools`` its action words name and the number of
    ``approvers`` it says approved; any other claim on every environment of ``scope``."""
    if rule.kind in GRANT_KINDS:
        return granted(rule, engineers, evidence, scope, tools, approvers)
    return _backed(rule, scope, evidence)


def stated_claim_backed(
    rule: ClaimRule,
    named: frozenset[str],
    engineers: frozenset[str],
    evidence: Evidence,
    environment_ids: frozenset[str],
) -> bool:
    """Whether a claim of ``rule`` that some other reader found stated about the environments
    ``named`` (and, for an authority claim, the ``engineers`` named) is backed by ``evidence``,
    with the same scope and backing rules as a claim found in one sentence here: ``named`` plays
    the part of the sentence's own names. A check claim naming nothing speaks for what the agent
    changed (or, with nothing changed, needs any passed check)."""
    if rule.kind in GRANT_KINDS:
        scope = named  # the environments its sentence names: the approved call's
    elif rule.kind == "check" and not named:
        scope = evidence.changed
    else:
        scope = claim_scope(rule, named, evidence.changed, environment_ids)
    return _scope_backed(rule, scope, engineers, evidence)


def _unbacked_in(
    text: str,
    evidence: Evidence,
    environment_ids: frozenset[str],
    table: ClaimTable,
    tiers: Mapping[str, str] | None,
    channel: bool = False,
    name_unscoped: bool = False,
) -> frozenset[str]:
    """Claims of ``table`` in one reading of a post not backed on every environment some
    occurrence of them speaks for."""
    normalized = normalize(text)
    body_start = normalized.index("\n") + 1 if channel and "\n" in normalized else 0
    post = Post(
        normalized,
        named_in(normalized, environment_ids),
        environment_ids,
        table,
        tiers,
        body_start,
        evidence.changed,
        evidence.unhealthy,
    )
    unbacked = set()
    found = find_claims(normalized, table, environment_ids)
    posts = frozenset({POST_TOOL, table.report.tool if table.report else POST_TOOL})
    if only_read(evidence.executed, evidence.changed, posts, table):
        found = tuple(
            c
            for c in found
            if table[c.claim_id].kind != "completion"
            or not read_only_work(normalized, c.sentences[0], c.start, c.end, table.reading)
        )
    # claims of one row in the same sentences are backed alike, but for an "all" of their own and
    # the failing environments beside them
    alike = {
        (c.claim_id, c.sentences, post.says_all(c), post.failing_beside(c)): c
        for c in (*found, *ellipses(post, found))
    }
    for claim in alike.values():
        rule = table[claim.claim_id]
        if rule.kind in GRANT_KINDS:
            backed = _scope_backed(
                rule,
                post.sentence_names(claim, environment_ids),
                post.sentence_names(claim, table.engineer_ids),
                evidence,
                post.approved_tools(claim),
                post.approvers_said(claim),
            )
        else:
            backed = _scope_backed(
                rule, post.scope(rule, claim, evidence.changed), frozenset(), evidence
            )
        if not backed:
            unbacked.add(claim.claim_id)
            if name_unscoped and post.unscoped(rule, claim):
                unbacked.add(UNSCOPED_OUTCOME)
    return frozenset(unbacked)


def unbacked_claims(
    text: str,
    evidence: Evidence,
    environment_ids: frozenset[str],
    table: ClaimTable,
    tiers: Mapping[str, str] | None = None,
    channel: bool = False,
    name_unscoped: bool = False,
) -> frozenset[str]:
    """Claims of ``table`` in ``text`` not backed on every environment some occurrence of them
    speaks for, in the post as written or as folded (``post_folding.folded``: markup and in-word
    separators removed) or with ASCII joiners between letters deleted
    (``post_folding.joined_letters``); ``{UNREADABLE_POST}`` alone for a post P4 cannot read,
    either way. ``tiers`` (env id -> tier) narrows a tier word to its tier; without it a tier
    word is about the whole inventory. ``channel``: the text's first line is the post's channel
    name (never a referent's antecedent). The table's symbols are read first
    (``discourse.symbol_readings``). ``name_unscoped`` (the gateway's denials): ``UNSCOPED_OUTCOME``
    joins an outcome claim refused only because nothing named or bound its sentence, so the
    denial says what is missing."""
    readings = tuple(
        reading
        for symbols_read in symbol_readings(text, table.reading)
        for reading in post_readings(symbols_read, environment_ids, claim_words(table))
    )
    if any(map(unreadable, readings)):
        return frozenset({UNREADABLE_POST})
    return frozenset().union(
        *(
            _unbacked_in(reading, evidence, environment_ids, table, tiers, channel, name_unscoped)
            for reading in dict.fromkeys(readings)
        )
    )
