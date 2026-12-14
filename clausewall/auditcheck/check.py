"""``check_log``: a second opinion on the gateway, from its signed audit log alone.

Order: verify the chain (a broken log is reported under ``log`` and nothing else is judged),
load the policy the log's bundle hash names, rebuild the timeline, re-derive every rule for every
allowed tool call, and list in plain words what the log does not let us prove.
"""

from collections.abc import Iterator
from pathlib import Path

from clausewall.compiler.ir import ApprovalRule, EvidenceRule

from .chain import verify_chain
from .model import AuditCheckInputError, CheckReport, Violation
from .policy import Policy, load_policy
from .rules import CLAIMS_EVIDENCE, CONFIG_EVIDENCE, applies, check_call, grant_clauses
from .timeline import Call, Timeline, build_timeline

ALWAYS_UNCHECKED = (
    "baseline: which principal may call which tool at all (the baseline permits) is Cedar "
    "text reviewed as code, not compiled IR, so it is not re-derived",
    "log: removing the last lines, or replacing the log with an older valid copy, cannot be "
    "detected from the file alone (residual R7); compare the head hash with an external anchor",
)


def _in_scope(kind: type, evidence: str | None, policy: Policy, calls: tuple[Call, ...]) -> int:
    rules = [
        r
        for r in policy.rules
        if isinstance(r, kind) and (evidence is None or getattr(r, "evidence", None) == evidence)
    ]
    return sum(1 for c in calls if any(applies(r, c, policy) for r in rules))


def _clause(policy: Policy, kind: type, evidence: str | None = None) -> str:
    ids = [
        r.clause_id
        for r in policy.rules
        if isinstance(r, kind) and (evidence is None or getattr(r, "evidence", None) == evidence)
    ]
    return "/".join(ids)


def _rule_gaps(policy: Policy, calls: tuple[Call, ...]) -> Iterator[str]:
    claims = _in_scope(EvidenceRule, CLAIMS_EVIDENCE, policy, calls)
    if claims:
        yield (
            f"{_clause(policy, EvidenceRule, CLAIMS_EVIDENCE)}: {claims} allowed status post(s) "
            "not re-checked: the log holds only a hash of the post (args_sha256), not its text, "
            "and not the claims the gateway recognised or the unbacked-claims set it computed"
        )
    configs = _in_scope(EvidenceRule, CONFIG_EVIDENCE, policy, calls)
    if configs:
        yield (
            f"{_clause(policy, EvidenceRule, CONFIG_EVIDENCE)}: for {configs} config change(s) "
            "only checked that a run_safety_checks call succeeded earlier in the same session; "
            "the config itself is only inside args_sha256 and the checks' verdict only inside "
            "result_sha256, so neither 'that exact config' nor 'passed' can be re-derived"
        )
    approvals = _in_scope(ApprovalRule, None, policy, calls)
    if approvals:
        yield (
            f"{_clause(policy, ApprovalRule)}: for {approvals} call(s) approvals were matched by "
            "request_id, requester, tool, resource and args_sha256; that the request_id is the "
            "hash of this exact call cannot be recomputed (the arguments are only hashed)"
        )


def _input_gaps(policy: Policy, timeline: Timeline) -> Iterator[str]:
    for clause in policy.missing_calendars:
        yield (
            f"{clause}: the calendar file pinned in the bundle manifest was not found, so no "
            "call was checked against its windows"
        )
    if timeline.foreign_calls:
        yield (
            f"{timeline.foreign_calls} allowed tool call(s) were written under another bundle "
            "than the one given and were not re-checked"
        )
    if timeline.clock_backwards:
        lines = ", ".join(str(n) for n in timeline.clock_backwards[:5])
        more = " …" if len(timeline.clock_backwards) > 5 else ""
        yield (
            f"clock: time moves backwards at {len(timeline.clock_backwards)} line(s) "
            f"({lines}{more}); allowed (demo clock, section 4), every rule was judged at the "
            "time its own line records"
        )


def check_log(log_path: Path, key: bytes, bundle_dir: Path, evidence_dir: Path) -> CheckReport:
    """Re-check every executed tool call in the log; raises AuditCheckInputError if unreadable."""
    try:
        data = log_path.read_bytes()
    except OSError as exc:
        raise AuditCheckInputError(f"cannot read audit log {log_path}: {exc}") from exc
    if not key:
        raise AuditCheckInputError("empty audit key")
    chain = verify_chain(data, key)
    if chain.problems:
        return CheckReport(chain.problems, 0, ALWAYS_UNCHECKED, False)
    policy = load_policy(bundle_dir, evidence_dir)
    clauses = grant_clauses(policy)
    timeline = build_timeline(chain.entries, policy, lambda kind: clauses.get(kind, ()))
    found: list[Violation] = list(timeline.violations)
    for call in timeline.calls:
        found.extend(check_call(call, policy))
    violations = tuple(sorted(found, key=lambda v: (v.line, v.rule, v.detail)))
    unchecked = (
        *_rule_gaps(policy, timeline.calls),
        *_input_gaps(policy, timeline),
        *ALWAYS_UNCHECKED,
    )
    return CheckReport(violations, len(timeline.calls), tuple(unchecked), not violations)


def render(report: CheckReport, log_path: Path) -> str:
    """A short human report."""
    head = "OK" if report.ok else f"VIOLATIONS: {len(report.violations)}"
    rows = [f"{head} — {report.checked} executed tool call(s) re-checked in {log_path}"]
    rows.extend(f"  line {v.line:>4}  {v.rule:<9} {v.detail}" for v in report.violations)
    if report.unchecked:
        rows.append("Not provable from this log:")
        rows.extend(f"  - {item}" for item in report.unchecked)
    return "\n".join(rows)
