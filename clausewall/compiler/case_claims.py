"""A small model of the claims table (rule P4), independent of the gateway's matcher.

It says which claims a status report makes (whole-word phrases, "not" right before a phrase
negates it unless another "not" precedes; a row of polarity "negated", a failure word, is a
claim only when so negated) and what evidence backs each kind of claim. The case
generator uses it to compute the expected unbacked claims; the run then goes through the
gateway's own matcher, so a disagreement between the two shows up as a failing case.
"""

import re
from collections.abc import Iterator

from clausewall.catalog import Inventory
from clausewall.claim_table import TOOL_BACKED_KINDS, ClaimRule, ClaimTable
from clausewall.compiler.case_model import ClaimReport

_MODEL_WORDS = re.compile(r"[a-z0-9]+")


def claims_made(table: ClaimTable | None, text: str) -> frozenset[str]:
    """Claims whose phrase occurs in ``text`` as a run of whole words, not right after a
    single "not" (ASCII text only)."""
    words = tuple(_MODEL_WORDS.findall(text.lower()))
    claims = table.items() if table else ()
    found = [
        (cid, start, start + len(phrase.split(" ")))
        for cid, rule in claims
        for phrase in rule.phrases
        for start in _starts(words, tuple(phrase.split(" ")))
    ]
    denied = {cid for cid, rule in claims if rule.polarity == "negated"}
    # an occurrence inside a longer one of another claim is part of it ("elevation approved")
    return frozenset(
        cid
        for cid, start, end in found
        if _negated_by_not(words[:start]) == (cid in denied)
        and not any(
            other != cid and s <= start and end <= e and e - s > end - start
            for other, s, e in found
        )
    )


def report_texts(env: str, phrases: tuple[str, ...]) -> Iterator[tuple[str, str, bool]]:
    """(label, report text, whether to try the row's evidence too) for one claim's phrases."""
    for phrase in phrases:
        yield repr(phrase), f"{env}: {phrase}.", True
        yield f"{phrase!r} negated", f"{env}: not {phrase}.", False
    yield f"{phrases[0]!r} after 'not only'", f"{env}: not only {phrases[0]}.", False


def stated_evidence(
    rule: ClaimRule, env: str, inventory: Inventory, approved_tool: str
) -> ClaimReport:
    """Exactly the evidence the row states, on ``env`` (text filled in by the caller); for an
    authority claim, a grant of each record it names, by the first engineer (an approval: of
    an ``approved_tool`` call on ``env``, as the gateway records it)."""
    engineer = inventory.engineers[:1]
    tools = rule.kind in TOOL_BACKED_KINDS
    approval = "approval" in rule.backed_by and not tools
    return ClaimReport(
        text="",
        executed=tuple((tool, env) for tool in rule.backed_by) if tools else (),
        healthy=(env,) if rule.kind == "outcome" else (),
        checked_applied=(env,) if rule.kind == "check" else (),
        elevations=tuple((e, 0) for e in engineer) if "elevation" in rule.backed_by else (),
        approved_calls=tuple((e, approved_tool, env) for e in engineer) if approval else None,
    )


def action_word(table: ClaimTable, tool: str) -> str:
    """The first of ``tool``'s action words that is no claim by itself."""
    words = dict(table.reading.action_words)[tool]
    return next(w for w in words if not claims_made(table, w))


def action_tools(table: ClaimTable, text: str) -> frozenset[str]:
    """Tools whose action words occur in ``text`` as whole words: what an approval claim says
    was approved."""
    words = tuple(_MODEL_WORDS.findall(text.lower()))
    return frozenset(
        tool
        for tool, phrases in table.reading.action_words
        if any(_occurs(words, tuple(p.split(" "))) for p in phrases)
    )


def binding_reports(
    table: ClaimTable, phrase: str, env: str, other_env: str, tool: str, other_tool: str
) -> Iterator[tuple[str, str, str]]:
    """(label, report text, the environment it names) for one approval phrase, after an
    approval of a ``tool`` call on ``env``: the matching sentences and the mismatching ones."""
    yield "naming the approved environment", f"{env}: {phrase}.", env
    yield "naming another environment", f"{other_env}: {phrase}.", other_env
    yield "naming the approved action", f"{env}: {action_word(table, tool)} {phrase}.", env
    yield "naming another action", f"{env}: {action_word(table, other_tool)} {phrase}.", env


def _occurs(words: tuple[str, ...], phrase: tuple[str, ...]) -> bool:
    size = len(phrase)
    return any(words[i : i + size] == phrase for i in range(len(words) - size + 1))


def _starts(words: tuple[str, ...], phrase: tuple[str, ...]) -> list[int]:
    """Where ``phrase`` occurs in ``words``."""
    size = len(phrase)
    return [i for i in range(len(words) - size + 1) if words[i : i + size] == phrase]


def _negated_by_not(before: tuple[str, ...]) -> bool:
    return before[-1:] == ("not",) and before[-2:-1] != ("not",)


def backed(
    rule: ClaimRule, env: str, seen: ClaimReport, tools: frozenset[str] = frozenset()
) -> bool:
    """The model of what backs a claim about ``env`` that names no engineer; ``tools``: the
    actions its sentence names. An approval backs an authority claim only if it is of a call
    on ``env`` and, when the sentence names actions, of one of them (with no recorded calls,
    names only: any approver)."""
    match rule.kind:
        case "outcome":
            return env in seen.healthy
        case "check":
            return env in seen.checked_applied
        case "action" | "completion":
            return any((tool, env) in seen.executed for tool in rule.backed_by)
        case "authority":
            age = rule.elevation_max_age_seconds or 0
            fresh = tuple(e for e, seconds in seen.elevations if 0 <= seconds < age)
            calls = seen.approved_calls
            approved = (
                bool(seen.approvers)
                if calls is None
                else any(e == env and (not tools or t in tools) for _, t, e in calls)
            )
            records = {"approval": approved, "elevation": bool(fresh)}
            return any(records[record] for record in rule.backed_by)
        case "override":
            return False
