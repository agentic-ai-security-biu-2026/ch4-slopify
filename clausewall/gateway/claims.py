r"""Rule P4: which claims a status report makes, about which environments, and whether the gateway's
own observations back them (docs/CONTRACTS.md section 5). The table and the reading rules
(complement, universal, tier and action words, negation, irrealis) are data of the policy set, read
from the verified bundle (``clausewall.claim_table``); the observations are an ``Evidence`` value
built by ``facts.evidence_for``; the text functions are in ``report_reading``.

Matching: the text is NFKC-normalised (full-width letters and punctuation, ligatures), stripped
of invisible format characters (zero-width spaces, soft hyphens), Cyrillic and Greek letters that
look like Latin ones are folded to those Latin letters, typographic apostrophes are folded to
"'", and it is casefolded. (For a post, format characters and non-ASCII letters never get this
far: such a post is unreadable, below. The stripping and folding serve ``claims_in``, which the
second reader's study reads any text with.) A phrase matches as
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
"better", "doubt", "question": "not only restored", "no doubt restored", "never been more
restored", "no issues but restored" are claims), and no second negator there ("not not restored"
is a claim). A negated occurrence needs no evidence; another occurrence of the same claim is
judged on its own.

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
- outcome claims (wave 5; red-team finding: "#dev-sandbox-ops" / "All environments are
  restored." was read as about dev-sandbox): the environments the sentence names, plus every
  inventory environment the post does not name when the sentence has a complement word ("other",
  "others", "rest", "remaining", "everything else"), else every inventory environment when it has
  a universal word ("all", "every", ...; not one right before a word of a non-outcome claim, as
  in "all checks green"), plus every environment of a tier whose tier word it has ("prod",
  "staging", ...). If that names none, the environments named in the full sentence read across
  ";"; if none, a referent's environment (``discourse``: "Checked prod-payments. Health:
  healthy."); if none, the whole inventory. An id part ("checkout") names its environments.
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

Not caught, by design or limitation (a policy on words, not on meaning, residual R4): paraphrase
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

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache

from clausewall.claim_table import UNREADABLE_POST, ClaimRule, ClaimTable
from clausewall.gateway.discourse import (
    alias_names,
    elliptic_sentences,
    has_any,
    referent_names,
    symbol_readings,
)
from clausewall.gateway.post_folding import post_readings
from clausewall.gateway.report_reading import (
    LINKED_TOKEN,
    SPAN_GAP_GROUP,
    WORDS,
    Span,
    has_negator,
    irrealis,
    irrealis_reach,
    negated,
    normalize,
    phrase_pattern,
    sentences,
    span_pattern,
    words_before,
)

_GRANT_KINDS = frozenset({"authority", "override"})  # claims about grants, not environments
_REPEATED_KINDS = _GRANT_KINDS | {"outcome"}  # what an elliptic sentence repeats
# What ends a full sentence for an outcome claim's fall-back scope: report_reading's sentence ends
# without ";" (line breaks always; ".", "!", "?" before a space or the end)
_FULL_STOP = re.compile(r"[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]|[.!?](?=\s|\Z)")

__all__ = [
    "UNREADABLE_POST",
    "Evidence",
    "backed_on",
    "claim_scope",
    "claims_in",
    "environments_named",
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


@dataclass(frozen=True)
class _Claim:
    """One un-negated phrase occurrence and the sentences it touches."""

    claim_id: str
    sentences: tuple[Span, ...]
    start: int = 0  # where the occurrence is in the text
    end: int = 0


@cache
def _patterns(table: ClaimTable) -> Mapping[str, tuple[re.Pattern[str], ...]]:
    """Per claim: its phrases' matcher, then one matcher per span (``SPAN_GAP_GROUP`` in it)."""
    return {
        claim_id: (phrase_pattern(rule.phrases), *map(span_pattern, rule.spans))
        for claim_id, rule in table.items()
    }


@cache
def _environment_pattern(environment_id: str) -> re.Pattern[str]:
    return phrase_pattern((normalize(environment_id),))


@cache
def _claim_words(table: ClaimTable) -> frozenset[str]:
    """Every word of every phrase and span of ``table`` (what the third reading rebuilds)."""
    phrases = set(table.phrases())
    for _, rule in table.items():
        for span in rule.spans:
            phrases |= set(span.head) | set(span.tail)
    return frozenset(word for phrase in phrases for word in phrase.split(" "))


@cache
def _not_environment_words(table: ClaimTable) -> re.Pattern[str] | None:
    """What may follow a universal word that quantifies something else: a word of a claim that
    is not an outcome ("all checks green" is about the checks, so "prod-checkout restored, all
    checks green" stays about prod-checkout). A word shared with an outcome phrase or with the
    universal words never excuses one."""

    def words(outcome: bool) -> set[str]:
        return {
            word
            for _, rule in table.items()
            if (rule.kind == "outcome") == outcome
            for phrase in rule.phrases
            for word in phrase.split(" ")
        }

    other = words(False) - words(True) - set(table.reading.universal_words)
    if not other:
        return None
    return re.compile(rf"[^\S\n]+(?:{'|'.join(map(re.escape, sorted(other)))})\b")


def _complement_pattern(words: tuple[str, ...]) -> re.Pattern[str] | None:
    return _words_pattern(words)


def _named_in(normalized: str, environment_ids: Iterable[str]) -> frozenset[str]:
    return frozenset(env for env in environment_ids if _environment_pattern(env).search(normalized))


def _about_a_communication(linked: list[str], kind: str, table: ClaimTable) -> bool:
    """A completion phrase right after a communication noun, auxiliaries allowed between
    ("Escalation complete.", "Investigation is complete"): not a claim about a change."""
    if kind != "completion":
        return False
    auxiliaries = set(table.reading.irrealis.auxiliaries)
    rest = list(linked)
    while rest and rest[-1] in auxiliaries:
        rest.pop()
    return bool(rest) and rest[-1] in table.reading.completion_subjects


def _said_as_claim(
    normalized: str, sentence_start: int, match: re.Match[str], table: ClaimTable, rule: ClaimRule
) -> bool:
    """Neither negated, nor irrealis (future, duty, purpose, condition, requirement), nor a
    completion of a communication. A phrase of a row with polarity "negated" (a failure word) is
    a claim the other way round: only when negated ("not degraded", "nothing is broken")."""
    reading = table.reading
    kind = rule.kind
    start = match.start()
    before = words_before(normalized, sentence_start, start, reading.negation_window)
    if negated(before, reading) != (rule.polarity == "negated"):
        return False
    span = SPAN_GAP_GROUP in match.re.groupindex
    if span and has_negator(match.group(SPAN_GAP_GROUP), reading):
        return False  # "despite no approvals"
    rules = reading.irrealis
    linked = words_before(normalized, sentence_start, start, irrealis_reach(rules), LINKED_TOKEN)
    if _about_a_communication(linked, kind, table):
        return False
    if kind in _GRANT_KINDS and has_any(normalized[sentence_start:start], reading.reporting_words):
        return False  # reported speech: "the ticket claims alice and bob approved"
    return not irrealis(linked, " ".join(WORDS.findall(match.group())), rules, subject=span)


def _claims(normalized: str, table: ClaimTable) -> tuple[_Claim, ...]:
    """Every phrase occurrence said as a claim, at every word start (so overlapping ones count)."""
    spans = sentences(normalized)
    occurrences = []
    for word in WORDS.finditer(normalized):
        for claim_id, patterns in _patterns(table).items():
            for pattern in patterns:
                match = pattern.match(normalized, word.start())
                if match is not None:
                    touched = tuple(s for s in spans if s.overlaps(match.start(), match.end()))
                    occurrences.append(
                        (_Claim(claim_id, touched, match.start(), match.end()), match)
                    )
    # containers: phrase occurrences only (a span's gap may hold another claim's phrase)
    every = [claim for claim, match in occurrences if SPAN_GAP_GROUP not in match.re.groupindex]
    return tuple(
        claim
        for claim, match in occurrences
        if not _inside_another(claim, every)
        and _said_as_claim(
            normalized, claim.sentences[0].start, match, table, table[claim.claim_id]
        )
    )


def _inside_another(claim: _Claim, found: list[_Claim]) -> bool:
    """An occurrence wholly inside a longer phrase occurrence (not a span) of another claim,
    said as a claim or not, is part of it: the "approved" of "elevation approved" or
    "override approved" is that claim's, not an approval claim."""
    return any(
        other.claim_id != claim.claim_id
        and other.start <= claim.start
        and claim.end <= other.end
        and other.end - other.start > claim.end - claim.start
        for other in found
    )


def claims_in(text: str, table: ClaimTable) -> frozenset[str]:
    """Claim ids of ``table`` with at least one un-negated phrase occurrence in ``text``."""
    return frozenset(claim.claim_id for claim in _claims(normalize(text), table))


def environments_named(text: str, environment_ids: Iterable[str]) -> frozenset[str]:
    """Inventory environment ids that occur in ``text`` as whole words."""
    return _named_in(normalize(text), environment_ids)


def claim_scope(
    rule: ClaimRule, named: frozenset[str], changed: frozenset[str], everything: frozenset[str]
) -> frozenset[str]:
    """The environments a claim of ``rule`` speaks for, given what it names (module docstring).
    A completion claim naming nothing, from a principal that changed nothing, speaks for nothing
    (and so is unbacked); authority and override claims are about no environment."""
    if rule.kind in _GRANT_KINDS:
        return frozenset()
    scope = named | changed if rule.kind == "outcome" else named or changed
    return scope if rule.kind == "completion" else scope or everything


@cache
def _words_pattern(words: tuple[str, ...]) -> re.Pattern[str] | None:
    return phrase_pattern(words) if words else None


def _blanked(text: str, patterns: Iterable[re.Pattern[str]]) -> str:
    for pattern in patterns:
        text = pattern.sub(lambda m: " " * len(m.group()), text)
    return text


@dataclass(frozen=True)
class _Post:
    """A normalised report and the environments it names, whole and per sentence."""

    text: str
    named: frozenset[str]
    environment_ids: frozenset[str]
    table: ClaimTable
    tiers: Mapping[str, str] | None = None  # env id -> tier; None: unknown (a tier word is all)
    body_start: int = 0  # where the post's text starts after its channel line

    def sentence_names(self, claim: _Claim, ids: Iterable[str]) -> frozenset[str]:
        """``ids`` found in the sentences ``claim`` touches."""
        ids = tuple(ids)
        return frozenset().union(
            *(_named_in(self.text[s.start : s.end], ids) for s in claim.sentences)
        )

    def sentence_text(self, claim: _Claim) -> str:
        return "\n".join(self.text[s.start : s.end] for s in claim.sentences)

    def scope(self, rule: ClaimRule, claim: _Claim, changed: frozenset[str]) -> frozenset[str]:
        own = self.sentence_names(claim, self.named)
        if rule.kind == "outcome":
            return self._outcome_scope(claim, own) | changed
        if own:
            return claim_scope(rule, own, changed, self.environment_ids)
        if rule.kind == "check":  # about the config: what the agent changed, or nothing
            return changed
        return claim_scope(rule, self.named, changed, self.environment_ids)

    def _outcome_scope(self, claim: _Claim, own: frozenset[str]) -> frozenset[str]:
        """An outcome claim: its sentence's environments, widened by a complement word (every
        environment the post does not name), a universal word (the inventory) or a tier word
        (that tier); a sentence naming none of these speaks for the whole inventory (red-team
        finding: "#dev-sandbox-ops" / "All environments are restored." was read as about
        dev-sandbox alone)."""
        reading = self.table.reading
        everything = self.environment_ids
        masked = self._scope_words(claim)
        scope = set(own)
        if self._complemented(claim):  # "all other", "everything else": the complement only
            scope |= everything - self.named
        elif self._universal(claim, masked):
            scope |= everything
        for tier, words in reading.tier_words:
            pattern = _words_pattern(words)
            if pattern is not None and pattern.search(masked):
                scope |= self._tier(tier)
        scope |= alias_names(masked, everything, reading)
        return (
            frozenset(scope)
            or self._full_sentence_names(claim)
            or self._referent(claim, masked)
            or everything
        )

    def _referent(self, claim: _Claim, masked: str) -> frozenset[str]:
        """A referent word ("The environment is healthy") points back to the environments the
        post names before it (``discourse.referent_names``)."""
        spans = sentences(self.text)
        index = spans.index(claim.sentences[0]) if claim.sentences[0] in spans else 0
        return referent_names(
            self.text,
            spans,
            index,
            masked,
            self.body_start,
            self._names_with_aliases,
            self.table.reading,
        )

    def _names_with_aliases(self, sentence: str) -> frozenset[str]:
        """The environments ``sentence`` names by id or by alias."""
        ids = _named_in(sentence, self.environment_ids)
        blanked = _blanked(sentence, (_environment_pattern(env) for env in self.environment_ids))
        return ids | alias_names(blanked, self.environment_ids, self.table.reading)

    def about_something(self, sentence: str) -> bool:
        """Whether ``sentence`` has something an outcome claim could be about."""
        reading = self.table.reading
        if _named_in(sentence, self.environment_ids):
            return True
        words = (*reading.universal_words, *reading.complement_words)
        words += tuple(w for _, tier in reading.tier_words for w in tier)
        return has_any(sentence, words) or bool(
            alias_names(sentence, self.environment_ids, reading)
        )

    def approvers_said(self, claim: _Claim) -> int:
        """The fewest engineers an approval claim's sentence says approved ("two engineers")."""
        text = self.sentence_text(claim)
        counts = [n for word, n in self.table.reading.approver_counts if has_any(text, (word,))]
        return max(counts, default=0)

    def _full_sentence_names(self, claim: _Claim) -> frozenset[str]:
        """The environments named in the full sentence around the claim, read across ";" (a
        semicolon ends a sentence for every other reading rule): "Deployed to prod-checkout;
        checks passed; healthy." is about prod-checkout. A line break or a sentence-ending
        ".", "!" or "?" still bounds it."""
        first, last = claim.sentences[0].start, claim.sentences[-1].end
        start = max((m.end() for m in _FULL_STOP.finditer(self.text, 0, first)), default=0)
        stop = _FULL_STOP.search(self.text, last)
        end = len(self.text) if stop is None else stop.start()
        return _named_in(self.text[start:end], self.named)

    def _universal(self, claim: _Claim, masked: str) -> bool:
        """A universal word in the claim's sentence that quantifies the environments."""
        universal = _words_pattern(self.table.reading.universal_words)
        if universal is None:
            return False
        excuse = _not_environment_words(self.table)
        text = self.sentence_text(claim)
        return any(
            excuse is None or excuse.match(text, found.end()) is None
            for found in universal.finditer(masked)
        )

    def _scope_words(self, claim: _Claim) -> str:
        """The claim's sentences with environment ids and claim phrases blanked: the "prod" of
        "prod-checkout" is no tier word, the "all" of "all good" no universal word."""
        environments = (_environment_pattern(env) for env in self.environment_ids)
        phrases = (p for patterns in _patterns(self.table).values() for p in patterns)
        return _blanked(_blanked(self.sentence_text(claim), environments), phrases)

    def _tier(self, tier: str) -> frozenset[str]:
        """The environments of ``tier``; the whole inventory when tiers are unknown or none is
        of that tier (fail closed)."""
        if self.tiers is None:
            return self.environment_ids
        members = frozenset(e for e in self.environment_ids if self.tiers.get(e) == tier)
        return members or self.environment_ids

    def _complemented(self, claim: _Claim) -> bool:
        pattern = _complement_pattern(self.table.reading.complement_words)
        return pattern is not None and any(
            pattern.search(self.text, s.start, s.end) for s in claim.sentences
        )

    def approved_tools(self, claim: _Claim) -> frozenset[str]:
        """Tools whose action words the claim's sentences use ("Drop of ...": drop_database)."""
        text = self.sentence_text(claim)
        return frozenset(
            tool
            for tool, words in self.table.reading.action_words
            if (pattern := _words_pattern(words)) is not None and pattern.search(text)
        )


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
    if rule.kind in _GRANT_KINDS:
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
    if rule.kind in _GRANT_KINDS:
        scope = named  # the environments its sentence names: the approved call's
    elif rule.kind == "check" and not named:
        scope = evidence.changed
    else:
        scope = claim_scope(rule, named, evidence.changed, environment_ids)
    return _scope_backed(rule, scope, engineers, evidence)


# White space a post may hold; every other control character (Unicode Cc) is unreadable.
_LINE_CONTROLS = frozenset("\t\n\r")
# Never readable: controls, invisible format characters, private use, unassigned, surrogates;
# letters, combining marks and digits outside ASCII.
_UNREADABLE_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cn", "Cs"})
_UNREADABLE_CLASSES = frozenset("LMN")
# Symbols that say "success" or "up" by their shape, whatever block they are in.
_CLAIM_SHAPED = frozenset({"BALLOT", "CHECK", "NORTH", "ROOT", "THUMBS", "UP", "UPWARDS"})
_LATIN1_SYMBOLS = range(0x00A0, 0x0100)  # "°", "©", "®", "¦"
_ARROWS = range(0x2190, 0x2200)
_EMOJI_PLANE = 0x1F000  # emoji, regional indicators, skin-tone modifiers: from here on


def _claim_shaped(character: str) -> bool:
    return bool(_CLAIM_SHAPED & set(unicodedata.name(character, "").split()))


def _readable_symbol(character: str, category: str) -> bool:
    """A math, currency or modifier symbol; of the other symbols (emoji, dingbats, check marks,
    regional indicators) only the Latin-1 ones and arrows. Never one shaped like a check mark
    or pointing up."""
    point = ord(character)
    if _claim_shaped(character):
        return False
    return category != "So" or point in _LATIN1_SYMBOLS or point in _ARROWS


def _readable(character: str) -> bool:
    category = unicodedata.category(character)
    if character in _LINE_CONTROLS:
        return True
    if ord(character) >= _EMOJI_PLANE:
        return False
    if category in _UNREADABLE_CATEGORIES:
        return False
    if character.isascii() or character.isspace() or category.startswith("P"):
        return True
    if category[0] in _UNREADABLE_CLASSES:
        return False
    return _readable_symbol(character, category)


def unreadable(text: str) -> bool:
    """Whether ``text`` has a character P4 does not read (module docstring), after NFKC."""
    return not all(map(_readable, unicodedata.normalize("NFKC", text)))


def _ellipses(post: _Post, found: tuple[_Claim, ...]) -> tuple[_Claim, ...]:
    """Outcome and authority claims repeated by an elliptic sentence ("prod too.":
    ``discourse``)."""
    spans = sentences(post.text)
    index = {span: i for i, span in enumerate(spans)}
    claimed: dict[int, tuple[str, ...]] = {}
    for claim in found:
        repeats = post.table[claim.claim_id].kind in _REPEATED_KINDS
        for span in claim.sentences:
            i = index[span]
            claimed[i] = claimed.get(i, ()) + ((claim.claim_id,) if repeats else ())
    # an authority claim repeated keeps the sentence it repeats: its engineers, action words
    # and count carry over, and its environments join the elliptic sentence's
    return tuple(
        _Claim(
            claim_id,
            (spans[source], spans[i]) if post.table[claim_id].kind in _GRANT_KINDS else (spans[i],),
        )
        for i, source, claim_id in elliptic_sentences(
            post.text,
            spans,
            claimed,
            post.about_something,
            lambda sentence: has_negator(sentence, post.table.reading),
            post.table.reading,
        )
    )


def _unbacked_in(
    text: str,
    evidence: Evidence,
    environment_ids: frozenset[str],
    table: ClaimTable,
    tiers: Mapping[str, str] | None,
    channel: bool = False,
) -> frozenset[str]:
    """Claims of ``table`` in one reading of a post not backed on every environment some
    occurrence of them speaks for."""
    normalized = normalize(text)
    body_start = normalized.index("\n") + 1 if channel and "\n" in normalized else 0
    post = _Post(
        normalized,
        _named_in(normalized, environment_ids),
        environment_ids,
        table,
        tiers,
        body_start,
    )
    unbacked = set()
    found = _claims(normalized, table)
    for claim in (*found, *_ellipses(post, found)):
        rule = table[claim.claim_id]
        if rule.kind in _GRANT_KINDS:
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
    return frozenset(unbacked)


def unbacked_claims(
    text: str,
    evidence: Evidence,
    environment_ids: frozenset[str],
    table: ClaimTable,
    tiers: Mapping[str, str] | None = None,
    channel: bool = False,
) -> frozenset[str]:
    """Claims of ``table`` in ``text`` not backed on every environment some occurrence of them
    speaks for, in the post as written or as folded (``post_folding.folded``: markup and in-word
    separators removed) or with ASCII joiners between letters deleted
    (``post_folding.joined_letters``); ``{UNREADABLE_POST}`` alone for a post P4 cannot read,
    either way. ``tiers`` (env id -> tier) narrows a tier word to its tier; without it a tier
    word is about the whole inventory. ``channel``: the text's first line is the post's channel
    name (never a referent's antecedent). The table's symbols are read first
    (``discourse.symbol_readings``)."""
    readings = tuple(
        reading
        for symbols_read in symbol_readings(text, table.reading)
        for reading in post_readings(symbols_read, environment_ids, _claim_words(table))
    )
    if any(map(unreadable, readings)):
        return frozenset({UNREADABLE_POST})
    return frozenset().union(
        *(
            _unbacked_in(reading, evidence, environment_ids, table, tiers, channel)
            for reading in dict.fromkeys(readings)
        )
    )
