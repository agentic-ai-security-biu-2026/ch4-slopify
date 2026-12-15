"""Test cases derived from the IR, run against a compiled bundle through the real decision engine.

The cases come from the IR (plus catalog, inventory and calendars), never from the Cedar, so a bug
in either the IR or the emitter shows up as a failing case.

Isolation: each case targets one rule R. For its request, every rule's facts start from a baseline
that satisfies all rules (a time outside every window, enough approvers, a fresh elevation, a
checked config, no unbacked claims); then only R's fact is perturbed. The expectation is computed
by a small IR-level model of *all* rules plus the fixed baseline permits (agents may call every
tool; engineers may only ``approve``/``elevate``), never assumed. If a rule other than R would
still fire, the case is kept but marked ``skipped`` with the reason, rather than run.

Claims cases (rule P4): for every phrase of the claims table, a status report containing it, once
with no evidence and once with exactly the evidence its row states, and once negated ("not ...",
no evidence: no claim); per claim, its first phrase after "not only" (a breaker: still a claim).
The expected unbacked claims come from a small model of the table (whole-word phrases, "not"
right before a phrase negates it unless another "not" precedes, the evidence each kind needs:
health, a write that ran, a checked config, an approval or a fresh elevation by the named
engineer; override claims need what no record gives);
when run,
the report goes through the gateway's own matcher with the bundle's copy of the table, and the
resulting fact through Cedar. So each signed row is shown to do what it says.

Approvals are bound to the call (rule P2's "this exact call"): a case on a call an approval rule
covers carries the approvals recorded (``ApprovedCall``: approver, requester, tool, resource, args
hash, age), and when run, the gateway's own functions (``mark_pending``, ``record_approval``,
``approvals_for_call`` under one shared request id, the worst case of an id collision, and
``fresh_approver_count``) must count exactly the case's ``fresh_approver_count``. Per approval
rule, one approval short of the count on the exact call plus one that must not count: of the
same call on another environment, of another tool, with other args, of another requester's
identical call, by the same engineer again, by the requester itself, exactly the window old,
dated in the future. For P4, after an engineer approved one call, an approval claim naming that
call's environment (or its action) is delivered and one naming another environment (or another
action) is refused (``Evidence.approved_calls``).

Re-read calls (CONTRACTS.md 6.1): a ``db_write`` the gateway reads as ``drop_database``, a
``db_query`` it reads as ``drop_database`` or ``db_write``. Each rule covering either tool of a
re-read gets that call (``evaluated_as``) with the rule violated and satisfied, decided as the
gateway decides it: against both actions, fail-closed (``engine.decide_reread``). A rule naming
only the tool called (``db_write``, or the Read group) thus fails its violated case on a gateway
that asks Cedar only about the evaluated action.

Modules: ``case_model`` (the stored ``Case``), ``case_generator`` (the IR-level model and the
cases it derives), ``case_claims`` (the model of the claims table), ``case_runner`` (running
and rendering). This module is their public face. ``gate`` uses it to let a bundle be written only
if its cases pass; it sits above both the compiler and the gateway, which never import it.
"""

from clausewall.cases.case_generator import ROLES, generate_cases, load_inputs
from clausewall.cases.case_model import (
    ApprovedCall,
    Case,
    ClaimReport,
    cases_from_json,
    cases_to_json,
)
from clausewall.cases.case_runner import CaseResult, render_results, run_case, run_cases

__all__ = [
    "ROLES",
    "ApprovedCall",
    "Case",
    "CaseResult",
    "ClaimReport",
    "cases_from_json",
    "cases_to_json",
    "generate_cases",
    "load_inputs",
    "render_results",
    "run_case",
    "run_cases",
]
