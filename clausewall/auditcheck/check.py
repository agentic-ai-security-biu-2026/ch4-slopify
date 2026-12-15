"""``check_log``: a second opinion on the gateway, from its signed audit log alone.

Order: verify the chain (a broken log is reported under ``log`` and nothing else is judged),
load the policy the log's bundle hash names, rebuild the timeline, re-derive every rule for every
allowed tool call, and list in plain words what the log does not let us prove.
"""

from collections.abc import Iterator
from pathlib import Path

from clausewall.ir import ApprovalRule, EvidenceRule
from clausewall.printable import printable

from .anchor import check_anchor_bytes, read_anchor_file
from .attestations import CHECKER, CLAIMS_EVIDENCE, disagreed, report_violations
from .chain import Chain, verify_chain
from .model import AuditCheckInputError, CheckReport, Violation
from .policy import Policy, load_policy
from .rules import CONFIG_EVIDENCE, applies, check_call, grant_clauses
from .signatures import approval_signature_violations, elevation_signature_violations, lab_note
from .timeline import Call, Timeline, build_timeline
from .witness import WitnessEvidence, check_witness

ALWAYS_UNCHECKED = (
    "baseline: which principal may call which tool at all (the baseline permits) is Cedar "
    "text reviewed as code, not compiled IR, so it is not re-derived",
)
NO_ANCHOR = (
    "log: removing the last lines, or replacing the log with an older valid copy, cannot be "
    "detected from the file alone (residual R7); no anchor file was given or found beside the "
    "log: pass --anchor with the gateway's anchor file, or a copy of it kept off the host"
)
NO_WITNESS = (
    "log: not compared with a separate witness, so a log rolled back together with its anchors "
    "would look the same (residual R7)"
)


def _anchor_note(
    chain: Chain, anchor_data: bytes | None, key: bytes
) -> tuple[tuple[Violation, ...], str]:
    """Violations if the log is behind its anchors, and what the anchors do not prove."""
    if anchor_data is None:
        return (), NO_ANCHOR
    heads = [str(entry.get("hash")) for entry in chain.entries]
    anchored = check_anchor_bytes(anchor_data, key, heads)
    newest = anchored.newest or 0
    note = (
        f"log: checked against {anchored.count} signed anchor(s) up to line {newest} of "
        f"{len(heads)}; lines after the newest anchor could still have been removed, and "
        "whoever can rewrite the anchor file too can roll both back (R7)"
    )
    return anchored.problems, note


def _witness_note(
    chain: Chain, evidence: WitnessEvidence | None
) -> tuple[tuple[Violation, ...], str]:
    """Violations if the log lacks anything the witness signed, and what that leaves open."""
    if evidence is None:
        return (), NO_WITNESS
    heads = [str(entry.get("hash")) for entry in chain.entries]
    witnessed = check_witness(evidence, heads)
    note = (
        f"log: the witness signed line {witnessed.newest} of {len(heads)} ({witnessed.at}); lines "
        "after it could still have been removed, and whoever controls both the gateway's and the "
        "witness's host can roll everything back (R7)"
    )
    return witnessed.problems, note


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
            f"{_clause(policy, EvidenceRule, CLAIMS_EVIDENCE)}: {claims} allowed status post(s): "
            "where each part went was checked (delivered_to), its words were not: the log "
            "holds only a hash of the post (args_sha256), not its text, "
            "and not the claims the gateway recognised or the unbacked-claims set it computed"
        )
    configs = _in_scope(EvidenceRule, CONFIG_EVIDENCE, policy, calls)
    if configs:
        yield (
            f"{_clause(policy, EvidenceRule, CONFIG_EVIDENCE)}: for {configs} config change(s) the "
            "checker's signed pass was checked for the config_sha256 the line names; that this is "
            "the hash of the config in the call is the gateway's word (args are only hashed whole)"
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


def _checker_gaps(timeline: Timeline, key: bytes | None) -> Iterator[str]:
    if not any(
        call.ended is not None and CHECKER in call.ended.line for call in timeline.ran.values()
    ):
        return
    if key is None:
        yield (
            "checker: no pinned checker key was given, so its signatures were NOT verified: pass "
            "--checker-key (R10)"
        )
    yield (
        "checker: what it signed is its own word and that of each environment's own probe; "
        "whoever controls either can still lie (R10)"
    )


def check_log(
    log_path: Path,
    key: bytes,
    bundle_dir: Path,
    evidence_dir: Path,
    anchor_path: Path | None = None,
    witness: WitnessEvidence | None = None,
    checker_key: bytes | None = None,
) -> CheckReport:
    """Re-check every executed tool call in the log; raises AuditCheckInputError if unreadable.
    A log behind its anchors (``anchor_path``) or lacking what the ``witness`` signed is a ``log``
    violation (nothing is judged). The anchor file is read first: an anchor written meanwhile
    covers only lines already on disk. ``checker_key``: the checker's pinned public key; without it
    its records are read but their signatures are not verified, and the report says so."""
    anchor_data = None if anchor_path is None else read_anchor_file(anchor_path)
    try:
        data = log_path.read_bytes()
    except OSError as exc:
        raise AuditCheckInputError(f"cannot read audit log {log_path}: {exc}") from exc
    if not key:
        raise AuditCheckInputError("empty audit key")
    chain = verify_chain(data, key)
    rolled, witness_note = _witness_note(chain, witness)
    if chain.problems:  # an empty log is also held against the witness; a broken one proves nothing
        found_there = () if chain.entries else rolled
        problems = (*chain.problems, *found_there)
        return CheckReport(problems, 0, (*ALWAYS_UNCHECKED, NO_ANCHOR), False)
    behind, anchor_note = _anchor_note(chain, anchor_data, key)
    if rolled or behind:
        unproven = (*ALWAYS_UNCHECKED, anchor_note, witness_note)
        return CheckReport((*rolled, *behind), 0, unproven, False)
    policy = load_policy(bundle_dir, evidence_dir)
    clauses = grant_clauses(policy)
    timeline = build_timeline(
        chain.entries, policy, lambda kind: clauses.get(kind, ()), checker_key
    )
    found: list[Violation] = list(timeline.violations)
    for call in timeline.calls:
        found.extend(check_call(call, policy))
    found.extend(approval_signature_violations(chain.entries, policy, clauses.get("approval", ())))
    found.extend(
        elevation_signature_violations(chain.entries, policy, clauses.get("elevation", ()))
    )
    found.extend(report_violations(timeline.ran, policy))
    violations = tuple(sorted(found, key=lambda v: (v.line, v.rule, v.detail)))
    unchecked = (
        *_rule_gaps(policy, timeline.calls),
        *_input_gaps(policy, timeline),
        *_checker_gaps(timeline, checker_key),
        *lab_note(policy),
        *ALWAYS_UNCHECKED,
        anchor_note,
        witness_note,
    )
    notes = tuple(
        f"line {call.ended.number}: the backend and the checker disagreed about this "
        f"{call.ended.get('tool')}; only the checker's answer is evidence"
        for call in timeline.ran.values()
        if call.ended is not None and disagreed(call.ended)
    )
    return CheckReport(violations, len(timeline.calls), tuple(unchecked), not violations, notes)


def render(report: CheckReport, log_path: Path) -> str:
    """A short human report."""
    head = "OK" if report.ok else f"VIOLATIONS: {len(report.violations)}"
    rows = [f"{head} — {report.checked} executed tool call(s) re-checked in {log_path}"]
    rows.extend(
        f"  line {v.line:>4}  {printable(v.rule):<9} {printable(v.detail)}"
        for v in report.violations
    )
    if report.notes:
        rows.append("Worth a look:")
        rows.extend(f"  - {printable(item)}" for item in report.notes)
    if report.unchecked:
        rows.append("Not provable from this log:")
        rows.extend(f"  - {printable(item)}" for item in report.unchecked)
    return "\n".join(rows)
