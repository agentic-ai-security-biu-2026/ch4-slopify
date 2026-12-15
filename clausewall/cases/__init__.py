"""Test cases derived from the IR, run against a compiled bundle through the real decision engine.

They come from the IR (with catalog, inventory and calendars), never from the Cedar, so a bug in
either shows up as a failing case.

- One rule at a time: every fact starts from a baseline that satisfies all rules, then only the
  target rule's fact changes. A small model of all rules plus the baseline permits computes the
  expectation. If another rule would fire too, the case is kept but marked ``skipped``, with why.
- Claims (P4): every phrase of the table, in a report with no evidence, with exactly the evidence
  its row states, and negated. The gateway's own matcher reads it.
- Approvals bind to one exact call (P2): one approval short, plus one that must not count (another
  environment, tool, args or requester; the same engineer; the requester; too old; in the future).
  The gateway's own functions must reach the same count.
- SQL re-read as another tool (CONTRACTS.md 6.1): decided against both actions.

``case_generator`` derives the cases, ``case_claims`` models the claims table, ``case_model`` is the
stored ``Case`` and ``case_runner`` runs them. ``gate`` writes a bundle only if its cases pass; the
compiler and the gateway never import this package.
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
