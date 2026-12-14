r"""Rule P4: which claims a status report makes, about which environments, and whether the
gateway's own observations back them (docs/CONTRACTS.md section 5). The table and the reading
rules (complement words, negation) are data of the policy set, read from the verified bundle
(``clausewall.claim_table``); the observations are an ``Evidence`` value built by
``facts.evidence_for``; the text functions are in ``report_reading``.

Matching: the text is NFKC-normalised (full-width letters and punctuation, ligatures), stripped
of invisible format characters (zero-width spaces, soft hyphens), Cyrillic and Greek letters that
look like Latin ones are folded to those Latin letters (so "r\u0435stored" with a Cyrillic "e"
matches), typographic apostrophes are folded to "'", and it is casefolded. A phrase matches as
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
- check claims ("checks passed") are about a config. In a sentence that names environments:
  the config applied on each of them passed the checks. In a sentence that names none, there is
  no fall-back to the environments named elsewhere in the post ("Safety checks passed. Waiting
  for an elevation to deploy to prod-payments." is not about prod-payments): the claim speaks
  for every environment this principal changed (each one's applied config must be checked);
  if it changed nothing, it is backed iff a ``run_safety_checks`` passed in this session.
- outcome claims, when that leaves nothing: every environment in the inventory.

Not caught, by design or limitation (a policy on words, not on meaning, residual R4):
paraphrase outside the table ("serving traffic normally"), other inflections, a word split inside
itself ("re-stored"), other languages, a claim split over two posts; anaphora across sentences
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
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache

from clausewall.claim_table import ClaimRule, ClaimTable
from clausewall.gateway.report_reading import (
    WORDS,
    Span,
    negated,
    normalize,
    phrase_pattern,
    sentences,
    words_before,
)

__all__ = [
    "Evidence",
    "backed_on",
    "claim_scope",
    "claims_in",
    "environments_named",
    "normalize",
    "unbacked_claims",
]


@dataclass(frozen=True)
class Evidence:
    """What the gateway itself observed for one principal's current session."""

    executed: frozenset[tuple[str, str]]  # (tool, env) of successful calls; env "" = platform
    healthy: frozenset[str]  # envs whose latest health reading is healthy and fresh
    checked_applied: frozenset[str]  # envs whose applied config passed the checks
    changed: frozenset[str]  # envs this principal changed through the gateway
    any_check_passed: bool = False  # a run_safety_checks passed in this session (any config)


@dataclass(frozen=True)
class _Claim:
    """One un-negated phrase occurrence and the sentences it touches."""

    claim_id: str
    sentences: tuple[Span, ...]


@cache
def _patterns(table: ClaimTable) -> Mapping[str, re.Pattern[str]]:
    return {claim_id: phrase_pattern(rule.phrases) for claim_id, rule in table.items()}


@cache
def _environment_pattern(environment_id: str) -> re.Pattern[str]:
    return phrase_pattern((normalize(environment_id),))


@cache
def _complement_pattern(words: tuple[str, ...]) -> re.Pattern[str] | None:
    return phrase_pattern(words) if words else None


def _named_in(normalized: str, environment_ids: Iterable[str]) -> frozenset[str]:
    return frozenset(env for env in environment_ids if _environment_pattern(env).search(normalized))


def _claims(normalized: str, table: ClaimTable) -> tuple[_Claim, ...]:
    """Every un-negated phrase occurrence, at every word start (so overlapping ones count)."""
    spans = sentences(normalized)
    reading = table.reading
    found = []
    for word in WORDS.finditer(normalized):
        for claim_id, pattern in _patterns(table).items():
            match = pattern.match(normalized, word.start())
            if match is None:
                continue
            touched = tuple(s for s in spans if s.overlaps(match.start(), match.end()))
            before = words_before(
                normalized, touched[0].start, match.start(), reading.negation_window
            )
            if not negated(before, reading):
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
    """The environments a claim of ``rule`` speaks for, given what it names (module docstring)."""
    scope = named | changed if rule.kind == "outcome" else named or changed
    return scope or everything


@dataclass(frozen=True)
class _Post:
    """A normalised report and the environments it names, whole and per sentence."""

    text: str
    named: frozenset[str]
    environment_ids: frozenset[str]
    complement: re.Pattern[str] | None

    def scope(self, rule: ClaimRule, claim: _Claim, changed: frozenset[str]) -> frozenset[str]:
        own = frozenset().union(
            *(_named_in(self.text[s.start : s.end], self.named) for s in claim.sentences)
        )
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
        case "action":
            return any((tool, environment) in evidence.executed for tool in rule.backed_by)


def _backed(rule: ClaimRule, scope: frozenset[str], evidence: Evidence) -> bool:
    """Backed on every environment of ``scope``. An empty scope is reached only by a check claim
    in a sentence naming nothing from a principal that changed nothing (or with an empty
    inventory): then a passed check of any config in this session backs it."""
    if not scope:
        return rule.kind == "check" and evidence.any_check_passed
    return all(backed_on(rule, env, evidence) for env in scope)


def unbacked_claims(
    text: str, evidence: Evidence, environment_ids: frozenset[str], table: ClaimTable
) -> frozenset[str]:
    """Claims of ``table`` in ``text`` not backed on every environment some occurrence of them
    speaks for."""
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
        scope = post.scope(rule, claim, evidence.changed)
        if not _backed(rule, scope, evidence):
            unbacked.add(claim.claim_id)
    return frozenset(unbacked)
