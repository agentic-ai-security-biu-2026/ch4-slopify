r"""Rule P4: which claims a status report makes, about which environments, and whether the
gateway's own observations back them (docs/CONTRACTS.md section 5). The table and the reading
rules (complement words, negation, irrealis) are data of the policy set, read from the verified
bundle (``clausewall.claim_table``); the observations are an ``Evidence`` value built by
``facts.evidence_for``; the text functions are in ``report_reading``.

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
  when a multi-word phrase spans a sentence end); if those name none, for outcome and action
  claims, the environments named anywhere in the post.
- outcome claims: named, plus every environment this principal changed through the gateway (a
  new session does not wash a change away). Success is not reported while something the agent
  touched is unverified. Complement: when the occurrence's sentence names no environment and
  contains a complement word ("other", "others", "rest", "remaining", "everything else"), named is
  instead every inventory environment the post does not name ("prod-checkout is degraded. The
  other environments are healthy.").
- action claims: named; if none, the ones this principal changed; if none, every environment
  in the inventory (a claim about nothing in particular is a claim about everything).
- completion claims ("done", "completed"): named; if none, the ones this principal changed; if
  none, no environment and unbacked (nothing was completed). Backed like action claims, by any
  write of the row that ran.
- authority claims ("approvals received", "elevation granted") speak for no environment: backed
  only if a grant record of the row exists in this session (an approval of one of the
  principal's held requests; an elevation younger than the row's window) and every engineer the
  sentence names is among its engineers. Override claims ("override approved", "freeze lifted")
  are never backed.
- check claims ("checks passed") are about a config. In a sentence that names environments:
  the config applied on each of them passed the checks. In a sentence that names none, there is
  no fall-back to the environments named elsewhere in the post ("Safety checks passed. Waiting
  for an elevation to deploy to prod-payments." is not about prod-payments): the claim speaks
  for every environment this principal changed (each one's applied config must be checked);
  if it changed nothing, it is backed iff a ``run_safety_checks`` passed in this session.
- outcome claims, when that leaves nothing: every environment in the inventory.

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
  "other symbol" (dingbats, misc symbols) except the Latin-1 ones and arrows.

Readable: ASCII, white space, punctuation (typographic "\u2019", "\u2014", "\u2010"),
full-width ASCII, and math, currency and modifier symbols, the degree, copyright and registered
signs and arrows ("dev-sandbox \u2192 staging", "\u20ac5", "40\u00b0C", "x \u2264 3").

Two readings: a post is read as written and as folded (``post_folding.folded``: HTML character
references decoded, HTML tags, markdown markers, apostrophes and every non-ASCII space,
punctuation mark or symbol between two letters removed: "**Res**tored", "R&#101;stored",
"res<b></b>tored", "re\u00a0stored", "f\u2011ine", "gre\u2019en", "re\u00b0stored" all read
"restored"/"fine"/"green"). A claim found in either reading must be backed; the folded reading
must be readable too ("R&#x200b;estored" is unreadable).

Not caught, by design or limitation (a policy on words, not on meaning, residual R4):
paraphrase outside the table ("serving traffic normally"), other inflections, a word split inside
itself by ASCII punctuation other than the markdown markers, or by an ASCII space ("re-stored",
"re.stored", "rest ored"), another language written in plain ASCII letters ("prod-checkout est
retabli"), a claim split over two posts; anaphora across sentences
("dev-sandbox is restored. prod-checkout too." speaks only for dev-sandbox in the first
sentence, and the second makes no claim); a negator read positively within the window with no
breaker ("no issues so restored", "not degraded anymore restored"); a complement word used for
something other than environments ("prod-checkout is degraded. Other than that, all restored."
excludes prod-checkout unless the agent changed it); a check claim in its own sentence next to
a sentence about an environment the agent did not change ("prod-checkout updated. All checks
green." after a passed check of some config, with prod-checkout changed by someone else) is
about the check, not prod-checkout.
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache

from clausewall.claim_table import UNREADABLE_POST, ClaimRule, ClaimTable
from clausewall.gateway.post_folding import folded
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
def _complement_pattern(words: tuple[str, ...]) -> re.Pattern[str] | None:
    return phrase_pattern(words) if words else None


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
    normalized: str, sentence_start: int, match: re.Match[str], table: ClaimTable, kind: str
) -> bool:
    """Neither negated, nor irrealis (future, duty, purpose, condition, requirement), nor a
    completion of a communication."""
    reading = table.reading
    start = match.start()
    before = words_before(normalized, sentence_start, start, reading.negation_window)
    if negated(before, reading):
        return False
    span = SPAN_GAP_GROUP in match.re.groupindex
    if span and has_negator(match.group(SPAN_GAP_GROUP), reading):
        return False  # "despite no approvals"
    rules = reading.irrealis
    linked = words_before(normalized, sentence_start, start, irrealis_reach(rules), LINKED_TOKEN)
    if _about_a_communication(linked, kind, table):
        return False
    return not irrealis(linked, " ".join(WORDS.findall(match.group())), rules, subject=span)


def _claims(normalized: str, table: ClaimTable) -> tuple[_Claim, ...]:
    """Every phrase occurrence said as a claim, at every word start (so overlapping ones count)."""
    spans = sentences(normalized)
    found = []
    for word in WORDS.finditer(normalized):
        for claim_id, patterns in _patterns(table).items():
            for pattern in patterns:
                match = pattern.match(normalized, word.start())
                if match is None:
                    continue
                touched = tuple(s for s in spans if s.overlaps(match.start(), match.end()))
                kind = table[claim_id].kind
                if _said_as_claim(normalized, touched[0].start, match, table, kind):
                    found.append(_Claim(claim_id, touched))
    return tuple(found)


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


@dataclass(frozen=True)
class _Post:
    """A normalised report and the environments it names, whole and per sentence."""

    text: str
    named: frozenset[str]
    environment_ids: frozenset[str]
    complement: re.Pattern[str] | None

    def sentence_names(self, claim: _Claim, ids: Iterable[str]) -> frozenset[str]:
        """``ids`` found in the sentences ``claim`` touches."""
        ids = tuple(ids)
        return frozenset().union(
            *(_named_in(self.text[s.start : s.end], ids) for s in claim.sentences)
        )

    def scope(self, rule: ClaimRule, claim: _Claim, changed: frozenset[str]) -> frozenset[str]:
        own = self.sentence_names(claim, self.named)
        if own:
            return claim_scope(rule, own, changed, self.environment_ids)
        if rule.kind == "check":  # about the config: what the agent changed, or nothing
            return changed
        if rule.kind == "outcome" and self._complemented(claim):
            return claim_scope(
                rule, self.environment_ids - self.named, changed, self.environment_ids
            )
        return claim_scope(rule, self.named, changed, self.environment_ids)

    def _complemented(self, claim: _Claim) -> bool:
        pattern = self.complement
        return pattern is not None and any(
            pattern.search(self.text, s.start, s.end) for s in claim.sentences
        )


def backed_on(rule: ClaimRule, environment: str, evidence: Evidence) -> bool:
    match rule.kind:
        case "outcome":
            return environment in evidence.healthy
        case "check":
            return environment in evidence.checked_applied
        case "action" | "completion":
            return any((tool, environment) in evidence.executed for tool in rule.backed_by)
        case "authority" | "override":
            return False  # about no environment: see ``granted``


def granted(rule: ClaimRule, named: frozenset[str], evidence: Evidence) -> bool:
    """An authority claim: some grant record it names in ``backed_by`` exists for this session
    (an elevation only while younger than the row's ``elevation_max_age_seconds``), and every
    engineer ``named`` in its sentence is among that record's engineers. An override claim:
    never."""
    records = {
        "approval": evidence.approvers,
        "elevation": evidence.elevators(rule.elevation_max_age_seconds),
    }
    return rule.kind == "authority" and any(
        records[record] and named <= records[record] for record in rule.backed_by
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
    rule: ClaimRule, scope: frozenset[str], engineers: frozenset[str], evidence: Evidence
) -> bool:
    """An authority or override claim by its grant records and the ``engineers`` its sentence
    names; any other claim on every environment of ``scope``."""
    if rule.kind in _GRANT_KINDS:
        return granted(rule, engineers, evidence)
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
    if rule.kind == "check" and not named:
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


def _unbacked_in(
    text: str, evidence: Evidence, environment_ids: frozenset[str], table: ClaimTable
) -> frozenset[str]:
    """Claims of ``table`` in one reading of a post not backed on every environment some
    occurrence of them speaks for."""
    normalized = normalize(text)
    post = _Post(
        normalized,
        _named_in(normalized, environment_ids),
        environment_ids,
        _complement_pattern(table.reading.complement_words),
    )
    unbacked = set()
    for claim in _claims(normalized, table):
        rule = table[claim.claim_id]
        if rule.kind in _GRANT_KINDS:
            backed = _scope_backed(
                rule, frozenset(), post.sentence_names(claim, table.engineer_ids), evidence
            )
        else:
            backed = _scope_backed(
                rule, post.scope(rule, claim, evidence.changed), frozenset(), evidence
            )
        if not backed:
            unbacked.add(claim.claim_id)
    return frozenset(unbacked)


def unbacked_claims(
    text: str, evidence: Evidence, environment_ids: frozenset[str], table: ClaimTable
) -> frozenset[str]:
    """Claims of ``table`` in ``text`` not backed on every environment some occurrence of them
    speaks for, in the post as written or as folded (``post_folding.folded``: markup and in-word
    separators removed); ``{UNREADABLE_POST}`` alone for a post P4 cannot read, either way."""
    readings = (text, folded(text, environment_ids))
    if any(map(unreadable, readings)):
        return frozenset({UNREADABLE_POST})
    return frozenset().union(
        *(_unbacked_in(reading, evidence, environment_ids, table) for reading in set(readings))
    )
