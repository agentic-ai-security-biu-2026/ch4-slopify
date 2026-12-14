"""audit check verifies the engineers' Ed25519 signatures in the approval and elevation grant
lines (residual R1)."""

import json
from pathlib import Path

import pytest

from clausewall.signing import lab_key_path, load_private_key, sign

from .conftest import AGENT, ALICE, BOB, PROD, History, found, lab_grant_signature

DELETE = "delete_environment"


def _held(history: History) -> str:
    history.elevate()
    history.call(DELETE, PROD, decision="require_approval")
    return history.request_id(DELETE, PROD)


def _approve_with(history: History, by: str, request: str, **signature: object) -> int:
    """An approval grant line whose signature is replaced field by field (None removes it)."""
    original = history._append

    def patched(event: str, **fields: object) -> int:
        if event == "grant":
            grant = dict(fields["grant"])  # type: ignore[call-overload]
            recorded = {**grant.get("signature", {}), **signature}
            grant["signature"] = {k: v for k, v in recorded.items() if v is not None}
            if signature.get("drop") is True:
                del grant["signature"]
            fields = {**fields, "grant": grant}
        return original(event, **fields)

    history._append = patched  # type: ignore[method-assign]
    try:
        return history.approve(by, request, DELETE, PROD)
    finally:
        history._append = original  # type: ignore[method-assign]


def test_signed_approvals_are_clean_and_lab_keys_are_named(history: History) -> None:
    request = _held(history)
    history.approve(ALICE, request, DELETE, PROD)
    history.approve(BOB, request, DELETE, PROD)
    history.call(DELETE, PROD)
    report = history.check()
    assert report.ok, report.violations
    assert any("lab keys" in item and "lab/keys/" in item for item in report.unchecked)


@pytest.mark.parametrize(
    ("signature", "detail"),
    [
        ({"drop": True}, "carries no approver signature"),
        ({"value": "AAAA"}, "has an invalid signature"),
        ({"requester": "Engineer::bob"}, "signed for another requester"),
        ({"signed_at": "2026-12-01T13:59:00Z"}, "does not count from the time it was signed"),
        ({"key_id": "ed25519:0000000000000000"}, "has an invalid signature"),
    ],
)
def test_an_approval_whose_signature_does_not_count_is_flagged(
    history: History, signature: dict[str, object], detail: str
) -> None:
    request = _held(history)
    line = _approve_with(history, ALICE, request, **signature)
    report = history.check()
    assert ("P2", line) in found(report)
    assert any(detail in v.detail for v in report.violations if v.line == line)


def test_bobs_signature_on_alices_line_is_flagged(history: History) -> None:
    request = _held(history)
    grant = {
        "request_id": request,
        "approver": "bob",
        "issued_at": history.ts,
        "tool": DELETE,
        "resource": f"Environment::{PROD}",
        **history.held_shown[request],
    }
    bobs = lab_grant_signature(grant, AGENT)
    assert bobs is not None
    line = _approve_with(history, ALICE, request, value=bobs["value"], key_id=bobs["key_id"])
    assert ("P2", line) in found(history.check())


def test_lines_of_another_bundle_are_not_judged_here(tmp_path: Path) -> None:
    other = History(tmp_path / "other.jsonl", bundle_sha256="0" * 64)
    other.start()
    other.session()
    request = _held(other)
    line = _approve_with(other, ALICE, request, drop=True)
    assert not any(v.line == line and "signature" in v.detail for v in other.check().violations)


def test_the_history_writer_signs_with_the_lab_keys() -> None:
    key = load_private_key(lab_key_path("alice"))
    assert sign(key, {"a": 1})["alg"] == "ed25519"


def _elevate_with(history: History, by: str = ALICE, **signature: object) -> int:
    """An elevation grant line whose signature is replaced field by field (``drop``: none)."""
    original = history._append

    def patched(event: str, **fields: object) -> int:
        if event == "grant":
            grant = dict(fields["grant"])  # type: ignore[call-overload]
            grant["signature"] = {**grant.get("signature", {}), **signature}
            if signature.get("drop") is True:
                del grant["signature"]
            fields = {**fields, "grant": grant}
        return original(event, **fields)

    history._append = patched  # type: ignore[method-assign]
    try:
        return history.elevate(by=by)
    finally:
        history._append = original  # type: ignore[method-assign]


def test_signed_elevations_are_clean(history: History) -> None:
    history.elevate()
    history.call("restart_service", PROD)
    assert history.check().ok


@pytest.mark.parametrize(
    ("signature", "detail"),
    [
        ({"drop": True}, "carries no engineer signature"),
        ({"value": "AAAA"}, "has an invalid signature"),
        ({"signed_at": "2026-12-01T13:59:00Z"}, "does not count from the time it was signed"),
        ({"key_id": "ed25519:0000000000000000"}, "has an invalid signature"),
    ],
)
def test_an_elevation_whose_signature_does_not_count_is_p3a(
    history: History, signature: dict[str, object], detail: str
) -> None:
    line = _elevate_with(history, **signature)
    report = history.check()
    assert ("P3a", line) in found(report)
    assert any(detail in v.detail for v in report.violations if v.line == line)


def test_bobs_elevation_signature_on_alices_line_is_flagged(history: History) -> None:
    _elevate_with(history, BOB)
    lines = [json.loads(raw) for raw in history.path.read_text(encoding="utf-8").splitlines()]
    signature = [line["grant"] for line in lines if line["event"] == "grant"][-1]["signature"]
    line = _elevate_with(history, ALICE, value=signature["value"], key_id=signature["key_id"])
    assert ("P3a", line) in found(history.check())


def test_an_approval_without_a_nonce_is_flagged(history: History) -> None:
    request = _held(history)
    line = _approve_with(history, ALICE, request, nonce=None)
    report = history.check()
    assert any("no nonce" in v.detail for v in report.violations if v.line == line)


def test_an_approval_signed_for_another_bundle_is_flagged(history: History) -> None:
    request = _held(history)
    grant = {
        "request_id": request,
        "approver": "bob",
        "issued_at": history.ts,
        "tool": DELETE,
        "resource": f"Environment::{PROD}",
        **history.held_shown[request],
    }
    other = lab_grant_signature(grant, AGENT, bundle_sha256="0" * 64)
    assert other is not None
    line = _approve_with(history, BOB, request, value=other["value"], nonce=other["nonce"])
    assert ("P2", line) in found(history.check())
