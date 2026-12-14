"""Running generated cases against a bundle through the real decision engine, and rendering them."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from clausewall.bundle import Bundle
from clausewall.compiler.case_model import Case
from clausewall.gateway.claims import unbacked_claims
from clausewall.gateway.engine import Outcome, ToolContext, decide

_REASON = {"allow": None, "require_approval": "approval_required"}


@dataclass(frozen=True)
class CaseResult:
    case: Case
    actual: Outcome | None  # None = skipped, not run
    reason: str | None
    policy_ids: tuple[str, ...]
    clauses: tuple[str, ...]
    passed: bool


def _expected_reason(case: Case) -> str | None:
    if case.expect != "deny":
        return _REASON[case.expect]
    return "policy_forbid" if case.blame else "no_matching_permit"


def _context(bundle: Bundle, case: Case) -> tuple[ToolContext, bool]:
    """The case's facts; for a claims case, ``unbacked_claims`` as the gateway's matcher
    computes it from the report with the bundle's table, and whether that is the expected set."""
    context = case.context()
    if case.report is None:
        return context, True
    if bundle.claims is None:
        return context, False
    report = case.report
    actual = unbacked_claims(report.text, report.evidence(), bundle.environment_ids, bundle.claims)
    return replace(context, unbacked_claims=actual), actual == context.unbacked_claims


def run_case(bundle: Bundle, case: Case) -> CaseResult:
    """A non-allow passes only if exactly the ``blame`` clauses determined it."""
    if case.skipped:
        return CaseResult(case, None, None, (), (), True)
    context, matched = _context(bundle, case)
    decision = decide(bundle, *case.uids(), context)
    passed = (
        matched
        and (decision.outcome, decision.reason) == (case.expect, _expected_reason(case))
        and (case.expect == "allow" or decision.clauses == case.blame)
    )
    return CaseResult(
        case, decision.outcome, decision.reason, decision.policy_ids, decision.clauses, passed
    )


def run_cases(bundle: Bundle, cases: Iterable[Case]) -> tuple[CaseResult, ...]:
    return tuple(run_case(bundle, case) for case in cases)


def _label(outcome: Outcome, reason: str | None, clauses: tuple[str, ...]) -> str:
    if outcome == "allow":
        return outcome
    return f"{outcome} by {','.join(clauses)}" if clauses else f"{outcome} ({reason})"


def render_results(results: Sequence[CaseResult]) -> str:
    """One line per case (✅ / ❌ / ⏭), then a summary line."""
    lines = []
    for r in results:
        case = r.case
        if r.actual is None:
            lines.append(f"⏭  {case.name} — {case.skipped}")
            continue
        expected = _label(case.expect, _expected_reason(case), case.blame)
        actual = _label(r.actual, r.reason, r.clauses)
        lines.append(f"{'✅' if r.passed else '❌'} {case.name} — {expected} → {actual}")
    skipped = sum(r.actual is None for r in results)
    failed = sum(not r.passed for r in results)
    lines.append(f"{len(results) - skipped - failed} passed, {failed} failed, {skipped} skipped")
    return "\n".join(lines) + "\n"
