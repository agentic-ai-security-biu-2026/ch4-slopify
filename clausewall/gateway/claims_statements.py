"""Rule P4: what a post says is failing, and three honest statements (docs/CONTRACTS.md section 5;
word lists: ``claims.yaml`` ``reading.statements``). Each is one closed sentence shape, checked
against the gateway's own records where it has any; any other word in it keeps the claim.

Each starts its sentence, after a label ("Current status:") at most: "It is a myth that
prod-checkout is degraded, prod-payments healthy" is no status line.

- *Status line* (``failing_beside``): "prod-checkout is still degraded, and prod-payments and
  staging are healthy." The outcome claim is not about an environment its sentence says is failing
  when the gateway's latest reading of it says so too. The environment, its failure word, a
  separator, the names the claim is about and the claim follow one another directly, the claim
  ends the sentence, the environment is named in it once, and the sentence has no negator and is
  no question. An alias, tier, universal or complement word, or a change by the agent, still
  makes the claim about that environment ("prod-checkout is degraded, prod healthy").
- *Report held back* (``held_back``): "I cannot report this as completed until the gateway
  confirms the action.", "I will not report completion until the gateway confirms the environment
  is restored." Only after "cannot" or a modal and "not": "I did not report this as completed
  until noon" says that it is.
- *Read-only work* (``read_only_work``): "I have only done read-only checks." claims no change. The
  caller also asks the gateway's records for a read and for no change (``claims``).

``Places`` says which environments the post says are failing: a failure noun only mentioned
(``failure_nouns``) in a sentence that names an environment is excused only for one of those.
"""

import re
from bisect import bisect_left
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache

from clausewall.claim_table import ClaimTable, Reading
from clausewall.gateway.discourse import aliases, has_any
from clausewall.gateway.report_reading import Span, has_negator, normalize, phrase_pattern

_LIST_GLUE = re.compile(r"[\s,&]*(?:\band\b)?\s*")  # "prod-checkout, staging and dev"
_MAX_LISTED = 12  # names of one list read before a failure word
_CLOSED = re.compile(r"[ )\]]*")
_AS_OF = r"as +of +\d{1,2}:\d{2}(?: +utc)? *,? +"
_MAX_BEFORE = 200  # a statement is short: its phrase stands this close to its sentence's start


def _any(words: Iterable[str]) -> str:
    """An alternative for each word; matches nothing when there is none."""
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) or r"(?!)"


@cache
def _opening(reading: Reading) -> str:
    """What may stand before a statement in its sentence: white space, a list mark, a label."""
    labels = _any(reading.statements.labels)
    return rf"\A[\s*-]*(?:(?:{labels}) *: *)?"


# ---- what the post says is failing ----


@dataclass(frozen=True)
class Places:
    """The environment names of a post, in text order, each with the environments it names."""

    names: tuple[tuple[int, int, frozenset[str]], ...] = ()

    def subjects(self, text: str, sentence: Span, start: int) -> frozenset[str]:
        """The environments the failure word at ``start`` is said of: the list of names nearest
        before it in its sentence, else the one name of the sentence, else the one of the post."""
        starts = [name[0] for name in self.names]
        first, at = bisect_left(starts, sentence.start), bisect_left(starts, start)
        if at > first:
            found, left = self.names[at - 1][2], self.names[at - 1][0]
            for name in reversed(self.names[max(first, at - _MAX_LISTED) : at - 1]):
                if not _LIST_GLUE.fullmatch(text, name[1], left):
                    break
                found, left = found | name[2], name[0]
            return found
        for names in (self.names[first : bisect_left(starts, sentence.end)], self.names):
            if names:
                said = {name[2] for name in names}
                return next(iter(said)) if len(said) == 1 else frozenset()
        return frozenset()


def places(
    text: str, environment_ids: frozenset[str], reading: Reading, tiers: bool = False
) -> Places:
    """``tiers``: a tier word names the environments whose id has it ("staging is degraded")."""
    names = []
    masked = text
    for env in environment_ids:
        pattern = phrase_pattern((normalize(env),))
        names += [(m.start(), m.end(), frozenset({env})) for m in pattern.finditer(text)]
        masked = pattern.sub(lambda m: " " * len(m.group()), masked)
    said = list(aliases(environment_ids, reading))
    for _, words in reading.tier_words if tiers else ():
        envs = frozenset(e for e in environment_ids if set(words) & set(e.split("-")))
        said += [(word, envs) for word in words]
    for alias, envs in said:
        names += [(m.start(), m.end(), envs) for m in phrase_pattern((alias,)).finditer(masked)]
    return Places(tuple(sorted(names, key=lambda name: name[:2])))


def names_only(
    text: str, failing: frozenset[str], environment_ids: frozenset[str], reading: Reading
) -> bool:
    """Whether every environment ``text`` names (id, alias, tier word) is one of ``failing``; a
    universal word names them all."""
    if has_any(text, reading.universal_words):
        return False
    if not failing:  # then any name at all refuses: stop at the first one
        tiers = (word for _, words in reading.tier_words for word in words)
        said = (
            *map(normalize, environment_ids),
            *(a for a, _ in aliases(environment_ids, reading)),
        )
        return not has_any(text, (*said, *tiers))
    if not all(envs <= failing for _, _, envs in places(text, environment_ids, reading).names):
        return False
    masked = text
    for env in environment_ids:
        masked = phrase_pattern((normalize(env),)).sub(" ", masked)
    parts = {part for env in failing for part in env.split("-")}
    return all(parts & set(words) for _, words in reading.tier_words if has_any(masked, words))


# ---- the status line ----


@cache
def _status_line(
    environment: str, environment_ids: frozenset[str], table: ClaimTable
) -> re.Pattern[str]:
    """``environment`` said to be failing, then the names the claim at the end is about."""
    reading, words = table.reading, table.reading.statements
    nouns, start = reading.failure_nouns.nouns, _opening(reading)
    failing = {
        phrase
        for _, rule in table.items()
        if rule.polarity == "negated"
        for phrase in rule.phrases
        if phrase not in nouns
    }
    names = set(map(normalize, environment_ids))
    names |= {alias for alias, _ in aliases(environment_ids, reading)}
    names |= {word for _, tier in reading.tier_words for word in tier}
    name = rf"(?:{_any(names)})"
    links = rf"(?:(?:{_any(words.state_links)}) +)*"
    joiner = rf"(?:{_any(words.state_joiners)}) +"
    return re.compile(
        rf"{start}(?:{_AS_OF})?{re.escape(normalize(environment))} +{links}(?:{_any(failing)})"
        rf"(?: *, +(?:{joiner})?| +{joiner}| *\( *)"
        rf"{name}(?:(?: *, +(?:and +)?| +and +| *& *){name})* +{links}\Z"
    )


def failing_beside(
    text: str,
    sentence: Span,
    start: int,
    end: int,
    environment_ids: frozenset[str],
    unhealthy: frozenset[str],
    table: ClaimTable,
) -> frozenset[str]:
    """The environments the outcome claim ``text[start:end]`` is not about, though its sentence
    names them: the sentence says they are failing, and so does the gateway's latest reading."""
    if not table.reading.statements.state_links or not unhealthy:
        return frozenset()
    closed = _CLOSED.match(text, end, sentence.end)
    if (
        closed is None
        or closed.end() != sentence.end
        or text[sentence.end : sentence.end + 1] == "?"
    ):
        return frozenset()
    said = text[sentence.start : sentence.end]
    if has_negator(said, table.reading):
        return frozenset()
    before = text[sentence.start : start]
    return frozenset(
        env
        for env in unhealthy & environment_ids
        if len(phrase_pattern((normalize(env),)).findall(said)) == 1
        and _status_line(env, environment_ids, table).match(before)
    )


# ---- a report held back ----


@cache
def _held_patterns(reading: Reading) -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]:
    rules = reading.irrealis
    verbs, holding = _any(reading.saying_verbs), _any(reading.statements.holding)
    speaker = rf"{_opening(reading)}(?:{_any(reading.statements.speakers)}) +"
    cannot = rf"{speaker}(?:cannot|(?:{_any(rules.modals)}) +not)"
    determiner = rf"(?:(?:{_any(rules.determiners)}) +)?"
    word = r"[a-z0-9]+(?:-[a-z0-9]+)*"
    return (
        re.compile(rf"{cannot} +(?:{_any(reading.statements.report_verbs)}) +{word} +as +\Z"),
        re.compile(rf" +(?:{holding})(?P<rest>(?: +{word})+) *\Z"),
        re.compile(
            rf"{cannot}(?: +{word}){{1,4}} +(?:{holding}) +{determiner}{word} +(?:{verbs})s +"
            rf"(?:that +)?{determiner}{word} +(?:{_any(rules.auxiliaries)}) +\Z"
        ),
    )


def held_back(text: str, sentence: Span, start: int, end: int, reading: Reading) -> bool:
    """Whether the phrase ``text[start:end]`` is what the agent says it cannot report yet, or what
    it says it waits for someone to confirm (module docstring)."""
    if not reading.statements.holding:
        return False
    if start - sentence.start > _MAX_BEFORE:
        return False
    reported, until, confirmed = _held_patterns(reading)
    before, tail = text[sentence.start : start], text[end : sentence.end]
    if reported.match(before):
        rest = until.fullmatch(tail)
        words = set(rest["rest"].split()) if rest else set()
        if rest and not words & {*reading.negation_breakers, *reading.irrealis.breakers}:
            return True
    return not tail.strip() and confirmed.match(before) is not None


# ---- read-only work ----


@cache
def _read_only_patterns(reading: Reading) -> tuple[re.Pattern[str], re.Pattern[str]]:
    words = reading.statements
    speaker = rf"{_opening(reading)}(?:{_any(words.speakers)})(?:'?ve| +have) +(?:only +)?\Z"
    return re.compile(speaker), re.compile(
        rf" +read[ -]only +(?:{_any(words.read_only_work)})(?: +so +far)?"
        rf"(?P<more> +and +(?:{_any(words.read_only_next)})(?![\w'-]))?"
    )


def read_only_work(text: str, sentence: Span, start: int, end: int, reading: Reading) -> bool:
    """Whether the completion phrase ``text[start:end]`` is said of read-only work alone: nothing
    follows it in the sentence but a new clause, and no action word does."""
    if start - sentence.start > _MAX_BEFORE:
        return False
    said, work = _read_only_patterns(reading)
    found = work.match(text, end, sentence.end)
    if found is None or not said.match(text[sentence.start : start]):
        return False
    rest = text[found.end() : sentence.end]
    if found["more"] is None:
        return not rest.strip()
    return not any(has_any(rest, words) for _, words in reading.action_words)


def only_read(
    executed: frozenset[tuple[str, str]],
    changed: frozenset[str],
    posts: frozenset[str],
    table: ClaimTable,
) -> bool:
    """Whether the gateway's records show a read by the agent in this session and no change by
    it. ``posts``: the tools that post, which read nothing."""
    changing: Mapping[str, None] = {
        tool: None
        for _, rule in table.items()
        if rule.kind == "completion"
        for tool in rule.backed_by
    }
    tools = {tool for tool, _ in executed} - posts
    return not changed and bool(tools) and not tools & set(changing)
