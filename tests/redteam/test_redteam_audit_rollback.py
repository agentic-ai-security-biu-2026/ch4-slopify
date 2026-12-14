"""R7: rolling the audit log back, against the gateway's signed anchors (anchor.py).

The attacker can write files on the gateway host but does not hold the receipt key, except where
a test says so. The operator exports the anchor file to a witness the host cannot write.
"""

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from clausewall.auditcheck import check_log
from clausewall.cli import main as cli_main
from clausewall.gateway import anchor as anchors
from clausewall.gateway.app import open_gateway
from clausewall.gateway.audit import AuditError, AuditLog, scan_log
from clausewall.gateway.config import load_config

from .conftest import DEMO_BUNDLE, KEY, PROD, Rig, StartRig

pytestmark = pytest.mark.redteam
RESTART = ("restart_service", {**PROD, "service": "web"})
EVIDENCE = DEMO_BUNDLE.with_name(DEMO_BUNDLE.name + ".evidence")


def _night(rig: Rig) -> None:
    session = rig.session()
    rig.elevate()
    rig.tool(session, *RESTART)
    rig.tool(session, "post_status", {"channel": "#oncall", "text": "Web restarted."})
    rig.deps.audit.checkpoint()  # the gateway's shutdown checkpoint: every line is anchored


def _anchor_of(rig: Rig) -> Path:
    return anchors.default_anchor_path(rig.audit_path)


def _keep(path: Path, lines: int) -> None:
    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:lines]))


def _verify(path: Path, anchor: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    return cli_main(["audit", "verify", str(path), "--anchor", str(anchor)])


def test_r7__an_allowed_call_is_anchored_before_it_runs(rig: Rig) -> None:
    session = rig.session()
    rig.elevate()
    seen: list[int] = []
    honest = rig.deps.backend

    def watching(tool: str, args: object) -> object:
        anchored = rig.deps.audit.latest_anchor()
        assert anchored is not None
        seen.append(anchored.line_count)
        return honest(tool, args)  # type: ignore[arg-type]

    rig.deps = replace(rig.deps, backend=watching)  # type: ignore[arg-type]
    rig.tool(session, *RESTART)
    allow = next(line for line in rig.lines() if line["tool"] == "restart_service")
    assert seen == [int(str(allow["seq"])) + 1]  # the allow line itself is anchored


def test_r7__dropping_only_the_result_line_is_refused(rig: Rig) -> None:
    _night(rig)
    rig.deps.audit.checkpoint()  # the gateway's shutdown checkpoint
    _keep(rig.audit_path, len(rig.lines()) - 1)
    with pytest.raises(AuditError, match="behind its anchors"):
        open_gateway(load_config(rig.config_env))


def test_r7__a_longer_log_from_another_run_is_refused(rigs: StartRig) -> None:
    rig, other = rigs(), rigs()
    _night(rig)
    for _ in range(3):
        _night(other)
    shutil.copy(other.audit_path, rig.audit_path)
    with pytest.raises(AuditError, match="was replaced"):
        open_gateway(load_config(rig.config_env))


def test_r7__truncating_both_files_is_caught_by_an_exported_anchor(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The attacker truncates the log and drops the anchor lines that cover the removed tail.
    The gateway restarts (documented residual), but the operator's exported copy refuses."""
    _night(rig)
    witness = tmp_path / "witness" / "audit.jsonl.anchors"
    witness.parent.mkdir()
    shutil.copy(_anchor_of(rig), witness)
    _keep(rig.audit_path, 3)
    covering = [a for a in _scan_anchors(rig) if a.line_count <= 3]
    _anchor_of(rig).write_bytes(b"".join(anchors.anchor_bytes(a, KEY.encode()) for a in covering))
    open_gateway(load_config(rig.config_env))  # the residual: both local files agree
    assert _verify(rig.audit_path, witness, monkeypatch) == 1
    report = check_log(rig.audit_path, KEY.encode(), DEMO_BUNDLE, EVIDENCE, witness)
    assert not report.ok and any("tail was removed" in v.detail for v in report.violations)


@pytest.mark.parametrize("how", ["deleted", "emptied"])
def test_r7__deleting_the_anchor_file_with_the_tail_is_refused(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """No key needed to delete or empty the anchor file: the gateway no longer trusts a
    non-empty log without anchors on first use. An operator's explicit adoption restarts it,
    and an exported anchor copy still catches the cut."""
    _night(rig)
    witness = tmp_path / "witness.anchors"
    shutil.copy(_anchor_of(rig), witness)
    _keep(rig.audit_path, 3)
    if how == "deleted":
        _anchor_of(rig).unlink()
    else:
        _anchor_of(rig).write_bytes(b"")
    with pytest.raises(AuditError, match="has 3 lines but no anchors"):
        open_gateway(load_config(rig.config_env))
    monkeypatch.setenv("CLAUSEWALL_AUDIT_ADOPT_UNANCHORED", "1")
    open_gateway(load_config(rig.config_env))  # adopted on purpose, with a warning
    assert _verify(rig.audit_path, witness, monkeypatch) == 1


def test_r7__anchors_signed_with_another_key_are_refused(rig: Rig) -> None:
    """Forging an anchor that matches a truncated log needs the receipt key."""
    _night(rig)
    _keep(rig.audit_path, 3)
    heads = [str(line["hash"]) for line in scan_log(rig.audit_path, KEY).lines]
    forged = anchors.Anchor(3, heads[-1], anchors.now_text(), None)
    _anchor_of(rig).write_bytes(anchors.anchor_bytes(forged, b"attacker-guess"))
    with pytest.raises(AuditError, match="bad signature"):
        open_gateway(load_config(rig.config_env))


@pytest.mark.xfail(
    strict=True,
    reason="R7 residual: with the receipt key, an attacker re-signs anchors for a shorter log; "
    "only an anchor copy outside the gateway host (or asymmetric signatures) catches it.",
)
def test_r7__with_the_key_both_files_can_be_rolled_back(rig: Rig) -> None:
    _night(rig)
    _keep(rig.audit_path, 3)
    heads = [str(line["hash"]) for line in scan_log(rig.audit_path, KEY).lines]
    forged = anchors.Anchor(3, heads[-1], anchors.now_text(), None)
    _anchor_of(rig).write_bytes(anchors.anchor_bytes(forged, KEY.encode()))
    with pytest.raises(AuditError):
        AuditLog(rig.audit_path, KEY)


def _scan_anchors(rig: Rig) -> tuple[anchors.Anchor, ...]:
    return anchors.read_anchors(_anchor_of(rig), KEY.encode(), required=True).anchors
