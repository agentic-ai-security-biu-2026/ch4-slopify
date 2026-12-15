"""Independent audit checker: re-derive every rule for every executed call from the signed log.

A second opinion on the gateway. It reads only the audit log, the bundle's data files and the
compiled IR; it does not import the gateway's decision code (``clausewall.gateway``) at all.
"""

from .check import check_log, render
from .model import AuditCheckInputError, CheckReport, Violation
from .witness import WitnessEvidence

__all__ = [
    "AuditCheckInputError",
    "CheckReport",
    "Violation",
    "WitnessEvidence",
    "check_log",
    "render",
]
