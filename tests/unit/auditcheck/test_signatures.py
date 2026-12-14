"""audit check verifies the approvers' Ed25519 signatures in the grant lines (residual R1)."""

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
