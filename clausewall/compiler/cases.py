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

Modules: ``case_model`` (the stored ``Case``), ``case_generator`` (the IR-level model and the
cases it derives), ``case_claims`` (the model of the claims table), ``case_runner`` (running
and rendering). This module is their public face.
"""

from clausewall.compiler.case_generator import ROLES, generate_cases, load_inputs
from clausewall.compiler.case_model import Case, ClaimReport, cases_from_json, cases_to_json
from clausewall.compiler.case_runner import CaseResult, render_results, run_case, run_cases

__all__ = [
    "ROLES",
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
