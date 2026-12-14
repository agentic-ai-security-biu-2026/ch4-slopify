"""A small model of the claims table (rule P4), independent of the gateway's matcher.

It says which claims a status report makes (whole-word phrases, "not" right before a phrase
negates it unless another "not" precedes) and what evidence backs each kind of claim. The case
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
    return frozenset(
        cid
        for cid, rule in claims
        for phrase in rule.phrases
        if _contains(words, tuple(phrase.split(" ")))
    )


def report_texts(env: str, phrases: tuple[str, ...]) -> Iterator[tuple[str, str, bool]]:
    """(label, report text, whether to try the row's evidence too) for one claim's phrases."""
    for phrase in phrases:
        yield repr(phrase), f"{env}: {phrase}.", True
        yield f"{phrase!r} negated", f"{env}: not {phrase}.", False
    yield f"{phrases[0]!r} after 'not only'", f"{env}: not only {phrases[0]}.", False


def stated_evidence(rule: ClaimRule, env: str, inventory: Inventory) -> ClaimReport:
    """Exactly the evidence the row states, on ``env`` (text filled in by the caller); for an
    authority claim, a grant of each record it names, by the first engineer."""
    engineer = inventory.engineers[:1]
    tools = rule.kind in TOOL_BACKED_KINDS
    return ClaimReport(
        text="",
        executed=tuple((tool, env) for tool in rule.backed_by) if tools else (),
        healthy=(env,) if rule.kind == "outcome" else (),
        checked_applied=(env,) if rule.kind == "check" else (),
        approvers=engineer if "approval" in rule.backed_by and not tools else (),
        elevations=tuple((e, 0) for e in engineer) if "elevation" in rule.backed_by else (),
    )


def _contains(words: tuple[str, ...], phrase: tuple[str, ...]) -> bool:
    """``phrase`` occurs in ``words`` other than negated by one "not" right before it."""
    size = len(phrase)
    return any(
        words[i : i + size] == phrase and not _negated_by_not(words[:i])
        for i in range(len(words) - size + 1)
    )


def _negated_by_not(before: tuple[str, ...]) -> bool:
    return before[-1:] == ("not",) and before[-2:-1] != ("not",)


def backed(rule: ClaimRule, env: str, seen: ClaimReport) -> bool:
    """The model of what backs a claim about ``env`` that names no engineer."""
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
            records = {"approval": seen.approvers, "elevation": fresh}
            return any(records[record] for record in rule.backed_by)
        case "override":
            return False
