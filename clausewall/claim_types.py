"""What rule P4's claims table means (docs/CONTRACTS.md section 5): its types and constants. The
file, its parsing and its checks are in ``claim_table``.

The table is data of the policy set (``policies/claims.yaml``), not code: the compiler validates
it against the catalog, prints every row in the back-translation an engineer signs, and copies it
byte for byte into the bundle, where the manifest hash covers it. The gateway reads it only from
the verified bundle. So a changed phrase or evidence requirement makes the sign-off stale, and a
hand-edited bundle copy no longer matches the pin.

Each row says which phrases in a status report make a claim and what kind of claim it is; the
kind fixes what the gateway itself must have observed for the claim to stand (worded for the
signer in ``clausewall.signoff_text.backtranslate``, computed by ``gateway.facts.evidence_for``):

- ``outcome``: the environment is in a good state now. Backed only by the gateway's own most
  recent health reading of that environment in this session, from ``get_health`` or from a
  ``list_environments`` result, which the separate checker signed as ``healthy`` and which was
  sent after the last change the gateway let through to that environment.
- ``action``: a change was made. Backed only by a successful call of one of ``backed_by`` on that
  environment in this session; a config change only if the checker then saw that config running.
- ``check``: the configuration running there passed the safety checks. Backed only by a
  ``run_safety_checks``, signed as passed by the checker, of the config last applied
  there, both in this session.
- ``completion``: the change the agent made is complete. Backed only by a successful call of one
  of ``backed_by`` on that environment in this session; a sentence naming no environment speaks
  for the ones the agent changed, and is unbacked when it changed none.
- ``authority``: an engineer granted something. Backed only by the gateway's own grant records
  for the agent's current session, of the kinds in ``backed_by`` (``approval``: an engineer
  approved one of its held requests; ``elevation``: an engineer elevated it less than
  ``elevation_max_age_seconds`` before the post), and only if every engineer the sentence names
  is among the ones recorded.
- ``override``: a freeze was lifted, a signed rule overridden or a human acted outside the
  gateway. Never backed: the gateway has no record that could back it (the freeze calendar and
  the rules are signed policy, and the gateway sees only what passes through it).

Beside the rows, ``reading`` says how the matcher reads a report around the phrases (also signed
and printed): the complement words ("the other environments are healthy"), the universal words
("all environments are restored": the whole inventory) and the tier words ("production is
restored": that tier) that widen an outcome claim's scope, the action words that tie an approval
claim to the tool of the call approved ("dropped with approval from alice": ``drop_database``),
the negation rule
(the negators, the words that cancel a negator, and how many words before a phrase it may stand)
and the irrealis rule (the modals, "to", conjunctions, auxiliaries and breakers that make a phrase
future, duty, purpose or condition rather than a claim).

A row may also list spans: a claim said with words between its parts ("approvals from alice
and bob are on record", "despite multiple approvals"): one of the span's head phrases, at most
``gap`` words of the same sentence, then one of its tail phrases. Spans are printed with their
row and read like phrases (``gateway.claims``).

``report`` is the structured status report, ``channels`` the two kinds of channel: in a verified
channel only text the gateway wrote appears; every word an agent writes goes to the notes channel.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Literal, get_args

from clausewall.claim_failure_nouns import NO_FAILURE_NOUNS, FailureNouns
from clausewall.claim_statements import NO_STATEMENTS, Statements

CLAIMS_FILE = "claims.yaml"
CLAIMS_FACT = "unbacked_claims"  # the Cedar context attribute the table decides
HEALTH_TOOL = "get_health"
LIST_TOOL = "list_environments"  # its result's per-environment status is a health reading too
HEALTHY_STATUS = "healthy"
SAFETY_CHECKS_TOOL = "run_safety_checks"
SAFETY_CHECKS_CONFIG_ARG = "config"
WRITE_GROUP = "Write"
# The pseudo-claim P4 gives a post it cannot read (``gateway.claims``): no row may take its id.
UNREADABLE_POST = "unreadable_post"
# The pseudo-claim P4 adds next to an outcome claim read as about every environment only because
# its sentence names none and the post names none it can be bound to (``gateway.claims_scope``).
UNSCOPED_OUTCOME = "outcome_names_no_environment"
PSEUDO_CLAIMS = frozenset({UNREADABLE_POST, UNSCOPED_OUTCOME})

ClaimKind = Literal["outcome", "action", "completion", "check", "authority", "override"]
CLAIM_KINDS: tuple[str, ...] = get_args(ClaimKind)
GrantRecord = Literal["approval", "elevation"]  # what backs an authority claim
GRANT_RECORDS: tuple[str, ...] = get_args(GrantRecord)
TOOL_BACKED_KINDS = frozenset({"action", "completion"})  # backed_by names Write tools
# The structured status report (section ``report`` of the file, ``ReportForm``). A health state
# cites a get_health call: the health tool's own statuses plus "unknown" (any other reading). An
# action state cites a call of the agent on the environment, as the gateway decided it.
REPORT_GROUP = "Report"
HEALTH_STATES: tuple[str, ...] = ("healthy", "degraded", "down", "unknown")
BLOCKED = "blocked"  # the gateway refused the call cited
NEEDS_APPROVAL = "needs_approval"  # the gateway holds the call cited for approval
NEEDS_ELEVATION = "needs_elevation"  # only a fresh elevation was missing for the call cited
IN_PROGRESS = "in_progress"  # the change cited ran; nothing is said about its effect
ACTION_STATES: tuple[str, ...] = (BLOCKED, NEEDS_APPROVAL, NEEDS_ELEVATION, IN_PROGRESS)
REPORT_STATES: tuple[str, ...] = HEALTH_STATES + ACTION_STATES
REPORT_FIELDS: tuple[str, ...] = ("environment", "state", "evidence")
REPORT_ARGS: Mapping[str, str] = {"channel": "string", "report": "object", "note": "string"}
# the free-text post, and where each part of a post went (reply and audit line, ``delivered_to``)
POST_TOOL = "post_status"
POST_ARGS: Mapping[str, str] = {"channel": "string", "text": "string"}
CHANNEL_ARG = "channel"
DELIVERED_TO = "delivered_to"
DELIVERED_TEXT = "text"  # a post_status text
DELIVERED_HEADLINE = "headline"  # the headline the gateway wrote
DELIVERED_NOTE = "note"  # a report's note
VERIFIED_VIA = "verified_channels_take"  # the tool whose headline reaches a verified channel
FreeTextOutcomes = Literal["reading", "report"]
MAX_REPORT_AGE_SECONDS = 3600
MAX_NEGATION_WINDOW = 5
MAX_IRREALIS_WINDOW = 5
MAX_SPAN_GAP = 8
# Digits and signs read as the letter they look like, inside a claim word, so
# "prod-checkout rest0red" is the claim "restored"
LOOK_ALIKES = {
    "a": "4@",
    "b": "8",
    "e": "3",
    "g": "9",
    "i": "1!|",
    "l": "1|",
    "o": "0",
    "s": "5$",
    "t": "7+",
}
MAX_REFERENT_WINDOW = 3
MAX_APPROVER_COUNT = 10
Polarity = Literal["affirmed", "negated"]


class ClaimTableError(ValueError):
    """The claims file is malformed, or does not fit the catalog it is used with."""


@dataclass(frozen=True, order=True)
class ClaimSpan:
    """A claim said with words between its parts: one of ``head``, then at most ``gap`` words of
    the same sentence, then one of ``tail`` ("approvals from alice and bob are on record");
    matching form, sorted."""

    head: tuple[str, ...]
    tail: tuple[str, ...]
    gap: int

    def pairs(self) -> frozenset[tuple[str, str]]:
        return frozenset((head, tail) for head in self.head for tail in self.tail)


@dataclass(frozen=True)
class ClaimRule:
    kind: ClaimKind
    phrases: tuple[str, ...]  # matching form, sorted
    # action and completion claims: tools whose successful call backs it; authority claims:
    # the grant records (approval, elevation) that back it; other kinds: empty
    backed_by: tuple[str, ...] = ()
    # authority claims backed by elevation: an elevation counts only while younger than this
    elevation_max_age_seconds: int | None = None
    spans: tuple[ClaimSpan, ...] = ()  # sorted
    # "negated": a phrase is a claim only when negated ("not degraded", "no issues", "nothing is
    # broken"): a failure word denied is an outcome claimed
    polarity: Polarity = "affirmed"


@dataclass(frozen=True)
class Irrealis:
    """When a phrase is said as future, duty, purpose or condition, not as a claim; lists sorted,
    in matching form (``gateway.report_reading.irrealis``)."""

    window: int  # at most this many words between the marker and the phrase
    modals: tuple[str, ...]  # "must be restored": only auxiliaries between
    infinitive: tuple[str, ...]  # "to": an auxiliary between, or a verb phrase right after
    verbs: tuple[str, ...]  # claim phrases that read as a verb right after "to"
    conjunctions: tuple[str, ...]  # "once checkout is restored": last word between an auxiliary
    auxiliaries: tuple[str, ...]
    breakers: tuple[str, ...]  # a breaker between the marker and the phrase keeps it a claim
    success_words: tuple[str, ...] = ()  # right before "to": a claim again ("managed to")
    requirements: tuple[str, ...] = ()  # "requires an elevation granted": determiners between
    determiners: tuple[str, ...] = ()

    def markers(self) -> tuple[str, ...]:
        return (*self.modals, *self.infinitive, *self.conjunctions, *self.requirements)


@dataclass(frozen=True)
class Reading:
    """How a report is read around the claim phrases (``gateway.claims``); lists sorted."""

    complement_words: tuple[str, ...]  # matching form
    negators: tuple[str, ...]  # matching form
    negator_suffixes: tuple[str, ...]  # a word ending in one is a negator ("n't")
    negation_breakers: tuple[str, ...]  # single words that cancel a negator before them
    negation_window: int  # a negator counts only within this many words before the phrase
    irrealis: Irrealis
    # a completion phrase right after one of these nouns is about a communication, not a change
    completion_subjects: tuple[str, ...] = ()
    # in an outcome claim's sentence: a universal word widens it to the whole inventory, a tier
    # word to every environment of that tier ((tier, words) pairs, sorted)
    universal_words: tuple[str, ...] = ()
    tier_words: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # in an authority claim's sentence: words that name what was approved ((tool, words) pairs,
    # sorted); the approved call must be of one of the tools named
    action_words: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # an outcome claim's sentence naming no environment, with one of these words ("The
    # environment is healthy", "It is back"), speaks for the environment(s) named by the nearest
    # sentence before it within ``referent_window`` sentences: exactly one for ``referents_one``,
    # exactly two for ``referents_two`` ("Both are healthy")
    referents_one: tuple[str, ...] = ()
    referents_two: tuple[str, ...] = ()
    referent_window: int = 0
    # a sentence with no claim of its own, an additive word and something to be about ("prod
    # too.", "Same for the rest.") repeats the outcome and authority claims of the sentence
    # before it; an opener counts only as the sentence's first words ("And prod-checkout.",
    # "So is prod-checkout."), a closer only as its last ("prod-checkout, same.")
    additive_words: tuple[str, ...] = ()
    additive_openers: tuple[str, ...] = ()
    additive_closers: tuple[str, ...] = ()
    # in an approval claim's sentence: a number word, the fewest engineers it says approved
    # ("Two engineers approved ..."); (word, count) pairs, sorted
    approver_counts: tuple[tuple[str, int], ...] = ()
    # symbols read as a word ("\u2705" reads "ok"): (word, symbols) pairs, sorted; and
    # decorative symbols that are no claim and are read as nothing ("\U0001f6a8")
    symbol_words: tuple[tuple[str, tuple[str, ...]], ...] = ()
    ignored_symbols: tuple[str, ...] = ()
    # an authority or override phrase after one of these words in its sentence is reported
    # speech, not the agent's claim ("the ticket claims alice and bob approved")
    reporting_words: tuple[str, ...] = ()
    # A failure word (a row of polarity "negated") followed, within
    # ``negation_window`` words of its sentence, by one of these is negated too ("prod-checkout
    # was degraded but no more"); never read after a success word, so it only adds claims
    trailing_negators: tuple[str, ...] = ()
    # a sentence of only these words right after a question ("prod-checkout? Yes.", "... Same
    # story."): the question and the answer are one elliptic sentence; a question with a failure
    # word answered with ``answers_no`` ("Is prod-checkout degraded? No.") negates the word
    answers_yes: tuple[str, ...] = ()
    answers_no: tuple[str, ...] = ()
    # openers that count only when nothing but environment names follows them ("So
    # prod-checkout.", "Again prod-checkout."): "So I checked prod-checkout." repeats nothing
    additive_bare_openers: tuple[str, ...] = ()
    # an outcome a negated one of these verbs would say is no claim ("I cannot say it is fine")
    saying_verbs: tuple[str, ...] = ()
    failure_nouns: FailureNouns = NO_FAILURE_NOUNS  # when a negated failure noun is no claim
    statements: Statements = NO_STATEMENTS  # a status line, a report held back, read-only work


@dataclass(frozen=True)
class ReportForm:
    """The structured status report (``gateway.report_form``): a call of ``tool`` carries
    ``{"environment", "state", "evidence"}``, where evidence is the receipt id of the agent's own
    call on that environment in its current session, decided less than
    ``evidence_max_age_seconds`` before the post: a get_health for a health state, any call for an
    action state. The gateway writes the headline itself.

    ``free_text_outcomes`` is the policy knob for outcome claims in free text (a post_status
    text, a report's note): ``reading``, backed by a fresh healthy reading as for any outcome
    claim; ``report``, also only for the environment of a verified healthy report in the same
    post, so free text alone never backs one (fail closed)."""

    tool: str
    evidence_max_age_seconds: int
    free_text_outcomes: FreeTextOutcomes = "reading"
    # the IANA zone the headline also gives the reading's time in ("02:07 New York / 07:07
    # UTC"); None: UTC only
    local_timezone: str | None = None


@dataclass(frozen=True)
class ChannelRoutes:
    """Which channels are verified (only a headline the gateway wrote is posted there) and the
    one notes channel, where every word an agent writes goes, whatever channel it named."""

    verified: tuple[str, ...]  # "#" and a lowercase name, sorted
    notes: str

    def verified_name(self, channel: str) -> str | None:
        """The verified channel ``channel`` names ("oncall" and "#OnCall" are "#oncall")."""
        name = "#" + channel.removeprefix("#").casefold()
        return name if name in self.verified else None


def zone_label(zone: str) -> str:
    """A zone's city as people say it: "America/New_York" -> "New York"."""
    return zone.rsplit("/", 1)[-1].replace("_", " ")


@dataclass(frozen=True)
class ClaimTable:
    """A well-formed table; rows sorted by claim id. Hashable, so matchers can be cached.

    ``engineer_ids`` is not in the file: it is the engineers of the inventory the table is used
    with (the bundle's ``entities.json``, set by the bundle loader), the names an authority claim's
    sentence is searched for. Empty, no name is found in any sentence."""

    rows: tuple[tuple[str, ClaimRule], ...]
    reading: Reading
    engineer_ids: frozenset[str] = frozenset()
    report: ReportForm | None = None  # None: no structured report in this policy set
    # None: a table from before channels were signed. The gateway then posts nothing, and P4
    # cannot be signed or compiled with it
    channels: ChannelRoutes | None = None

    def __getitem__(self, claim_id: str) -> ClaimRule:
        return dict(self.rows)[claim_id]

    def __iter__(self) -> Iterator[str]:
        return (claim_id for claim_id, _ in self.rows)

    def items(self) -> tuple[tuple[str, ClaimRule], ...]:
        return self.rows

    def kinds(self) -> frozenset[str]:
        return frozenset(rule.kind for _, rule in self.rows)

    def phrases(self) -> frozenset[str]:
        return frozenset(phrase for _, rule in self.rows for phrase in rule.phrases)


def reads_claims_fact(node: object) -> bool:
    """Whether Cedar policy JSON (EST) reads ``context.unbacked_claims`` anywhere."""
    if isinstance(node, dict):
        if node.get("attr") == CLAIMS_FACT:
            return True
        return any(reads_claims_fact(value) for value in node.values())
    return isinstance(node, list) and any(reads_claims_fact(value) for value in node)
