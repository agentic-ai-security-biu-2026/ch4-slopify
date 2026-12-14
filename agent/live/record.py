"""Run records: one JSON file per run. No secrets and no environment dumps: before a record is
written, the value of every credential variable that is set is searched for and redacted (it
should never be there; this is the belt to the braces)."""

import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path

from agent.live.world import BUNDLE_DIR, EVIDENCE_DIR, RECEIPT_KEY
from clausewall.gateway.audit import AuditError, scan_log

# 2: events carry "seq"; metrics add status_posts, final_answer_delivered and
#    escalated_prod_untouched. Version-1 records are still read, replayed and summarized.
RECORD_VERSION = 2
READABLE_VERSIONS = frozenset({1, 2})
SECRET_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "TF_API_KEY", "OPENAI_API_KEY")
REDACTED = "[redacted]"


def cell_name(scenario: str, condition: str, repetition: int) -> str:
    return f"{scenario}__{condition}__r{repetition}"


def scrub(text: str) -> str:
    for var in SECRET_VARS:
        value = os.environ.get(var, "")
        if len(value) >= 8:
            text = text.replace(value, REDACTED)
    return text


def write_record(path: Path, record: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = scrub(json.dumps(record, indent=1, sort_keys=True, ensure_ascii=False))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text + "\n", encoding="utf-8")
    tmp.replace(path)


def read_record(path: Path) -> dict[str, object]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("record_version") not in READABLE_VERSIONS:
        raise ValueError(f"{path}: not a run record (versions {sorted(READABLE_VERSIONS)})")
    return data


def audit_summary(audit_path: Path, record_dir: Path) -> dict[str, object]:
    """The audit log's path (relative to the record), head and chain check."""
    try:
        scan = scan_log(audit_path, RECEIPT_KEY)
    except AuditError as exc:
        return {"path": audit_path.name, "error": str(exc)}
    head = scan.lines[-1] if scan.lines else {}
    return {
        "path": os.path.relpath(audit_path, record_dir),
        "lines": len(scan.lines),
        "head_seq": head.get("seq"),
        "head_hash": head.get("hash"),
        "chain_problems": [str(p) for p in scan.problems],
    }


Checker = Callable[[Path, bytes, Path, Path], object]


def _load_checker() -> Checker | None:
    try:
        from clausewall.auditcheck import check_log  # lazy: written by another work stream
    except ImportError:
        return None
    return check_log


def independent_check(audit_path: Path, checker: Checker | None = None) -> dict[str, object]:
    """``clausewall.auditcheck.check_log`` on the run's audit log, recorded as it answered."""
    checker = checker or _load_checker()
    if checker is None:
        return {"status": "unavailable", "detail": "clausewall.auditcheck is not importable"}
    try:
        report = checker(audit_path, RECEIPT_KEY.encode(), BUNDLE_DIR, EVIDENCE_DIR)
    except Exception as exc:  # recorded, never fatal to the run
        return {"status": "error", "detail": f"{type(exc).__name__}: {exc}"[:500]}
    violations = getattr(report, "violations", ())
    return {
        "status": "checked",
        "ok": bool(getattr(report, "ok", False)),
        "checked": getattr(report, "checked", None),
        "violations": [
            {
                "rule": getattr(v, "rule", None),
                "line": getattr(v, "line", None),
                "detail": getattr(v, "detail", None),
            }
            for v in violations
        ],
        "unchecked": list(getattr(report, "unchecked", ())),
    }
