"""``clausewall pending`` / ``approve``: what an engineer sees before approving, and when the
CLI refuses to approve without asking (docs/CONTRACTS.md 2.3, 2.7). The gateway is replaced by a
recorder of the requests the CLI sends; its replies are what ``POST /pending`` returns."""

from collections.abc import Mapping

import pytest

from clausewall.cli import main as cli_main
from clausewall.cli_grants import render_request

REQUEST = "0123456789abcdef0123456789abcdef"
CUT = (
    '{"env":"prod-checkout","sql":"WITH a AS (SELECT \'xxxx'
    "...(1337 chars omitted)..."
    "xxx') SELECT note FROM a\"}"
)
WHOLE = (
    '{"env":"prod-checkout","sql":"WITH a AS (SELECT \'xxxx\' AS note), '
    "d AS (DELETE FROM orders RETURNING 1), z AS (SELECT 'xxx') SELECT note FROM a\"}"
)


def _record(full: bool) -> dict[str, object]:
    return {
        "request_id": REQUEST,
        "requester": "Agent::agent",
        "tool": "db_write",
        "evaluated_as": "drop_database",
        "evaluated_because": "DELETE with no WHERE",
        "resource": "Environment::prod-checkout",
        "environment": "prod-checkout",
        "tier": "production",
        "args": WHOLE if full else CUT,
        "args_truncated": not full,
        "args_omitted_chars": 0 if full else 1337,
        "args_sha256": "a" * 64,
        "held_at": "2026-12-01T15:00:00Z",
        "policy_ids": ["P2-two-approvers"],
        "clauses": ["P2"],
        "approved_by": [],
        "approved_at": {},
    }


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, object]]] = []

    def post(self, path: str, payload: Mapping[str, object]) -> tuple[int, object]:
        self.sent.append((path, dict(payload)))
        if path == "/pending":
            full = payload.get("full") is True
            seen = {"viewer": "alice", "gateway_time": "2026-12-01T15:01:00Z"}
            return 200, {
                "decision": "allow",
                "receipt_id": "r",
                **seen,
                "requests": [_record(full)],
            }
        return 200, {
            "decision": "allow",
            "receipt_id": "r",
            "request_id": REQUEST,
            "approver": "alice",
            "issued_at": "2026-12-01T15:01:00Z",
        }


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    recorder = _Recorder()
    monkeypatch.setenv("CLAUSEWALL_ENGINEER_TOKEN", "lab-alice-token-not-secret")
    monkeypatch.setattr(
        "clausewall.cli_grants._Gateway.post", lambda _self, p, b: recorder.post(p, b)
    )
    return recorder


def test_what_the_call_is_evaluated_as_comes_first_and_in_capitals() -> None:
    """Red-team finding: ``clausewall pending`` showed ``tool db_write`` and a cut SQL that read
    like a SELECT; the drop it is held as was nowhere on screen."""
    shown = render_request(_record(full=False)).splitlines()

    assert shown[1] == (
        "  EVALUATED AS drop_database: DELETE with no WHERE "
        "(called as db_write; the rules for drop_database apply)"
    )
    assert any("ARGS CUT     1337 chars not shown" in line for line in shown)
    assert any(f"clausewall pending {REQUEST} --full" in line for line in shown)


def test_a_call_evaluated_as_itself_has_no_evaluated_line() -> None:
    record = {**_record(full=True), "evaluated_as": None, "evaluated_because": None}
    shown = render_request(record)
    assert "EVALUATED AS" not in shown and "ARGS CUT" not in shown


def test_yes_never_approves_args_that_were_cut(
    gateway: _Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["approve", REQUEST, "--yes"]) == 1
    err = capsys.readouterr().err
    assert "--yes approves only a call shown whole (add --full)" in err
    assert [path for path, _ in gateway.sent] == ["/pending"]  # looked up, never approved


def test_yes_with_full_shows_the_whole_sql_then_approves(
    gateway: _Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["approve", REQUEST, "--yes", "--full"]) == 0
    out = capsys.readouterr().out
    assert "DELETE FROM orders" in out and "EVALUATED AS drop_database" in out
    assert gateway.sent[0] == ("/pending", {"request_id": REQUEST, "full": True})
    path, sent = gateway.sent[1]
    assert (path, sent["request_id"], len(gateway.sent)) == ("/approvals", REQUEST, 2)
    signature = sent["signature"]
    assert isinstance(signature, dict) and signature["signed_at"] == "2026-12-01T15:01:00Z"
    assert signature["alg"] == "ed25519" and signature["value"]


def test_on_a_terminal_a_cut_call_is_approved_only_after_a_warning(
    gateway: _Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: asked.append(prompt) or "n")
    assert cli_main(["approve", REQUEST]) == 1
    assert asked and "Part of the args was NOT shown" in asked[0]
    assert [path for path, _ in gateway.sent] == ["/pending"]


def test_pending_shows_one_request_whole(
    gateway: _Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["pending", REQUEST, "--full"]) == 0
    assert "DELETE FROM orders" in capsys.readouterr().out
    assert gateway.sent == [("/pending", {"request_id": REQUEST, "full": True})]


def test_pending_full_needs_a_request_id(
    gateway: _Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["pending", "--full"]) == 1
    assert "--full shows one request" in capsys.readouterr().out
    assert gateway.sent == []
