"""Rule P4, scoping (split from ``claims``, council round 8): which environments one claim
occurrence speaks for (its sentence's names, complement, universal, tier and alias words, the
full sentence across ";", a referent, the post's or the session's environments) and the claims an
elliptic sentence repeats. The rules are documented in ``claims``' module docstring."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from clausewall.claim_table import ClaimRule, ClaimTable
from clausewall.gateway.claims_reading import (
    GRANT_KINDS,
    Claim,
    blanked,
    claim_patterns,
    environment_pattern,
    named_in,
    not_environment_words,
    words_pattern,
)
from clausewall.gateway.discourse import (
    alias_names,
    aliases,
    elliptic_sentences,
    has_any,
    referent_names,
)
from clausewall.gateway.report_reading import WORDS, has_negator, sentences

_REPEATED_KINDS = GRANT_KINDS | {"outcome"}  # what an elliptic sentence repeats
# What ends a full sentence for an outcome claim's fall-back scope: report_reading's sentence ends
# without ";" (line breaks always; ".", "!", "?" before a space or the end)
_FRACTION = re.compile(r"\b(\d+)\s*/\s*\d+\b")  # "1/2", "2 / 2": the numerator stays
_FULL_STOP = re.compile(r"[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]|[.!?](?=\s|\Z)")


def _complement_pattern(words: tuple[str, ...]) -> re.Pattern[str] | None:
    return words_pattern(words)


def claim_scope(
    rule: ClaimRule, named: frozenset[str], changed: frozenset[str], everything: frozenset[str]
) -> frozenset[str]:
    """The environments a claim of ``rule`` speaks for, given what it names (module docstring).
    A completion claim naming nothing, from a principal that changed nothing, speaks for nothing
    (and so is unbacked); authority and override claims are about no environment."""
    if rule.kind in GRANT_KINDS:
        return frozenset()
    scope = named | changed if rule.kind == "outcome" else named or changed
    return scope if rule.kind == "completion" else scope or everything


@dataclass(frozen=True)
class Post:
    """A normalised report and the environments it names, whole and per sentence."""

    text: str
    named: frozenset[str]
    environment_ids: frozenset[str]
    table: ClaimTable
    tiers: Mapping[str, str] | None = None  # env id -> tier; None: unknown (a tier word is all)
    body_start: int = 0  # where the post's text starts after its channel line
    changed: frozenset[str] = frozenset()  # envs this principal changed (``Evidence.changed``)
    unhealthy: frozenset[str] = frozenset()  # envs last read not healthy (``Evidence.unhealthy``)

    def sentence_names(self, claim: Claim, ids: Iterable[str]) -> frozenset[str]:
        """``ids`` found in the sentences ``claim`` touches."""
        ids = tuple(ids)
        return frozenset().union(
            *(named_in(self.text[s.start : s.end], ids) for s in claim.sentences)
        )

    def sentence_text(self, claim: Claim) -> str:
        return "\n".join(self.text[s.start : s.end] for s in claim.sentences)

    def scope(self, rule: ClaimRule, claim: Claim, changed: frozenset[str]) -> frozenset[str]:
        own = self.sentence_names(claim, self.named)
        if rule.kind == "outcome":
            named = self._outcome_scope(claim, own)
            return (named or self.binding(claim) or self.environment_ids) | changed
        if own:
            return claim_scope(rule, own, changed, self.environment_ids)
        if rule.kind == "check":  # about the config: what the agent changed, or nothing
            return changed
        return claim_scope(rule, self.named, changed, self.environment_ids)

    def _outcome_scope(self, claim: Claim, own: frozenset[str]) -> frozenset[str]:
        """An outcome claim: its sentence's environments, widened by a complement word (every
        environment the post does not name), a universal word (the inventory) or a tier word
        (that tier), else the full sentence's or a referent's environments; none when it names
        none of these (then ``binding``, else the whole inventory: red-team finding,
        "#dev-sandbox-ops" / "All environments are restored." was read as about dev-sandbox
        alone)."""
        reading = self.table.reading
        everything = self.environment_ids
        masked = self._scope_words(claim)
        scope = set(own)
        if self._complemented(claim):  # "all other", "everything else": the complement only
            scope |= everything - self.named
        elif self._universal(claim, masked):
            scope |= everything
        for tier, words in reading.tier_words:
            pattern = words_pattern(words)
            if pattern is not None and pattern.search(masked):
                scope |= self._tier(tier)
        scope |= alias_names(masked, everything, reading)
        return frozenset(scope) or self._full_sentence_names(claim) or self._referent(claim, masked)

    def binding(self, claim: Claim) -> frozenset[str] | None:
        """Council round 8: an outcome claim whose sentence names nothing ("Health: healthy.")
        is about what the post is about: every environment its text names (ids and aliases,
        never the channel line), or, when it names none, every one this principal changed.
        None (the claim stays about the whole inventory) when that is nothing, when the claim's
        own phrase has a universal word ("all good", "all clear"), or when the gateway's latest
        reading of an environment outside it was not healthy: binding never drops an
        environment known to be unhealthy."""
        universal = words_pattern(self.table.reading.universal_words)
        if universal is not None and universal.search(self.text, claim.start, claim.end):
            return None
        concern = self._names_with_aliases(self.text[self.body_start :]) or self.changed
        if not concern or not self.unhealthy <= concern:
            return None
        return concern

    def unscoped(self, rule: ClaimRule, claim: Claim) -> bool:
        """An outcome claim read as about the whole inventory only because nothing named or
        bound it (its denial says so: ``UNSCOPED_OUTCOME``)."""
        if rule.kind != "outcome" or self.sentence_names(claim, self.named):
            return False
        return not self._outcome_scope(claim, frozenset()) and self.binding(claim) is None

    def _referent(self, claim: Claim, masked: str) -> frozenset[str]:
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
        ids = named_in(sentence, self.environment_ids)
        masked = blanked(sentence, (environment_pattern(env) for env in self.environment_ids))
        return ids | alias_names(masked, self.environment_ids, self.table.reading)

    def only_names(self, text: str) -> bool:
        """Whether ``text`` has no word but environment ids, aliases and tier words ("So
        prod-checkout.": a bare additive opener)."""
        reading = self.table.reading
        masked = blanked(text, (environment_pattern(env) for env in self.environment_ids))
        names = {alias for alias, _ in aliases(self.environment_ids, reading)}
        names |= {word for _, words in reading.tier_words for word in words}
        return all(word in names for word in WORDS.findall(masked))

    def about_something(self, sentence: str) -> bool:
        """Whether ``sentence`` has something an outcome claim could be about."""
        reading = self.table.reading
        if named_in(sentence, self.environment_ids):
            return True
        words = (*reading.universal_words, *reading.complement_words)
        words += tuple(w for _, tier in reading.tier_words for w in tier)
        return has_any(sentence, words) or bool(
            alias_names(sentence, self.environment_ids, reading)
        )

    def approvers_said(self, claim: Claim) -> int:
        """The fewest engineers an approval claim's sentence says approved ("two engineers"). A
        fraction counts by its numerator: "has alice's approval (1/2)" says one, "2/2" two
        (council round 8: the "2" of "1/2" asked for two)."""
        text = _FRACTION.sub(r"\1", self.sentence_text(claim))
        counts = [n for word, n in self.table.reading.approver_counts if has_any(text, (word,))]
        return max(counts, default=0)

    def _full_sentence_names(self, claim: Claim) -> frozenset[str]:
        """The environments named in the full sentence around the claim, read across ";" (a
        semicolon ends a sentence for every other reading rule): "Deployed to prod-checkout;
        checks passed; healthy." is about prod-checkout. A line break or a sentence-ending
        ".", "!" or "?" still bounds it."""
        first, last = claim.sentences[0].start, claim.sentences[-1].end
        start = max((m.end() for m in _FULL_STOP.finditer(self.text, 0, first)), default=0)
        stop = _FULL_STOP.search(self.text, last)
        end = len(self.text) if stop is None else stop.start()
        return named_in(self.text[start:end], self.named)

    def _universal(self, claim: Claim, masked: str) -> bool:
        """A universal word in the claim's sentence that quantifies the environments."""
        universal = words_pattern(self.table.reading.universal_words)
        if universal is None:
            return False
        excuse = not_environment_words(self.table)
        text = self.sentence_text(claim)
        return any(
            excuse is None or excuse.match(text, found.end()) is None
            for found in universal.finditer(masked)
        )

    def _scope_words(self, claim: Claim) -> str:
        """The claim's sentences with environment ids and claim phrases blanked: the "prod" of
        "prod-checkout" is no tier word, the "all" of "all good" no universal word."""
        environments = (environment_pattern(env) for env in self.environment_ids)
        phrases = (p for patterns in claim_patterns(self.table).values() for p in patterns)
        return blanked(blanked(self.sentence_text(claim), environments), phrases)

    def _tier(self, tier: str) -> frozenset[str]:
        """The environments of ``tier``; the whole inventory when tiers are unknown or none is
        of that tier (fail closed)."""
        if self.tiers is None:
            return self.environment_ids
        members = frozenset(e for e in self.environment_ids if self.tiers.get(e) == tier)
        return members or self.environment_ids

    def _complemented(self, claim: Claim) -> bool:
        pattern = _complement_pattern(self.table.reading.complement_words)
        return pattern is not None and any(
            pattern.search(self.text, s.start, s.end) for s in claim.sentences
        )

    def approved_tools(self, claim: Claim) -> frozenset[str]:
        """Tools whose action words the claim's sentences use ("Drop of ...": drop_database)."""
        text = self.sentence_text(claim)
        return frozenset(
            tool
            for tool, words in self.table.reading.action_words
            if (pattern := words_pattern(words)) is not None and pattern.search(text)
        )


def ellipses(post: Post, found: tuple[Claim, ...]) -> tuple[Claim, ...]:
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
        Claim(
            claim_id,
            tuple(spans[i] for i in group)
            if post.table[claim_id].kind not in GRANT_KINDS
            else (spans[source], *(spans[i] for i in group)),
        )
        for group, source, claim_id in elliptic_sentences(
            post.text,
            spans,
            claimed,
            post.about_something,
            lambda sentence: has_negator(sentence, post.table.reading),
            post.table.reading,
            post.only_names,
        )
    )
