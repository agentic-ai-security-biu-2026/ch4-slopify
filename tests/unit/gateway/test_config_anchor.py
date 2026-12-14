"""``CLAUSEWALL_AUDIT_ANCHOR_PATH`` (residual R7): where the gateway writes the audit log's signed
checkpoints; unset, beside the log as ``<log>.anchors``."""

import json
from pathlib import Path

from clausewall.gateway.app import open_gateway
from clausewall.gateway.audit import AuditLog
from clausewall.gateway.config import load_config

ROOT = Path(__file__).resolve().parents[3]
ENV = {
    "CLAUSEWALL_TOKENS": json.dumps({"agent-token-config-0001": "Agent::agent"}),
    "CLAUSEWALL_BUNDLE": str(ROOT / "build" / "demo-bundle"),
    "CLAUSEWALL_RECEIPT_KEY": "config-receipt-key-not-secret",
}


def test_unset_means_beside_the_log() -> None:
    assert load_config(ENV).anchor_path is None
    assert load_config({**ENV, "CLAUSEWALL_AUDIT_ANCHOR_PATH": ""}).anchor_path is None


def test_the_gateway_anchors_where_it_is_told(tmp_path: Path) -> None:
    anchors = tmp_path / "anchors" / "audit.jsonl.anchors"
    anchors.parent.mkdir()
    config = load_config(
        {
            **ENV,
            "CLAUSEWALL_AUDIT_PATH": str(tmp_path / "audit" / "audit.jsonl"),
            "CLAUSEWALL_AUDIT_ANCHOR_PATH": str(anchors),
        }
    )
    assert config.anchor_path == anchors
    deps = open_gateway(config)
    assert isinstance(deps.audit, AuditLog)
    anchor = deps.audit.checkpoint()
    assert anchor is not None and anchors.is_file()
    assert not (tmp_path / "audit" / "audit.jsonl.anchors").exists()
