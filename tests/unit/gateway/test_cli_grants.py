"""``clausewall pending`` / ``approve`` / ``elevate``: what an engineer sees before approving,
when the CLI refuses to approve without asking, and when it refuses to sign a record whose signed
fields are not what it showed (docs/CONTRACTS.md 2.3, 2.4, 2.7). The gateway is replaced by a
recorder of the requests the CLI sends; its replies are what ``POST /pending`` returns."""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from clausewall.canonical import sha256_json
from clausewall.cli import main as cli_main
from clausewall.cli_grants import render_request, url_problem
from clausewall.signing import (
    approval_payload_of,
    elevation_payload,
    load_keys_file,
    verify,
)
from clausewall.sql_statements import UNAPPROVED_WRITE

ROOT = Path(__file__).resolve().parents[3]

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
        "evaluated_because": UNAPPROVED_WRITE,
        "resource": "Environment::prod-checkout",
        "environment": "prod-checkout",
        "tier": "production",
        "args": WHOLE if full else CUT,
        "args_truncated": not full,
        "args_omitted_chars": 0 if full else 1337,
        "args_sha256": sha256_json(json.loads(WHOLE)),
        "nonce": "5" * 32,
        "held_at": "2026-12-01T15:00:00Z",
        "policy_ids": ["P2-two-approvers"],
        "clauses": ["P2"],
        "approved_by": [],
        "approved_at": {},
    }


BUNDLE = "b" * 64
SEEN = {"viewer": "alice", "gateway_time": "2026-12-01T15:01:00Z", "bundle_sha256": BUNDLE}
SESSION = "s-" + "7" * 32


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, object]]] = []
        self.forged: dict[str, object] = {}  # fields the (lying) gateway changes in its record

    def post(self, path: str, payload: Mapping[str, object]) -> tuple[int, object]:
        self.sent.append((path, dict(payload)))
        if path == "/pending" and "agent" in payload:
            body = {"decision": "allow", "receipt_id": "r", **SEEN, "requests": []}
            return 200, {**body, "agent": payload["agent"], "session_id": SESSION}
        if path == "/pending":
            full = payload.get("full") is True
            return 200, {
                "decision": "allow",
                "receipt_id": "r",
                **SEEN,
                "requests": [{**_record(full), **self.forged}],
            }
        if path == "/elevations":
            return 200, {
                "decision": "allow",
                "receipt_id": "r",
                "agent": payload["agent"],
                "session_id": SESSION,
                "granted_at": "2026-12-01T15:01:00Z",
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
        f"  EVALUATED AS drop_database: {UNAPPROVED_WRITE} "
        "(called as db_write; the rules for drop_database apply)"
    )
    assert any("ARGS CUT     1337 chars not shown" in line for line in shown)
    assert any(f"clausewall pending {REQUEST} --full" in line for line in shown)


def test_a_call_evaluated_as_itself_has_no_evaluated_line() -> None:
    record = {**_record(full=True), "evaluated_as": None, "evaluated_because": None}
    shown = render_request(record)
    assert "EVALUATED AS" not in shown and "ARGS CUT" not in shown


@pytest.mark.parametrize("options", [[], ["--yes"]])
def test_cut_args_are_refused_at_once_and_never_asked_about(
    gateway: _Recorder,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    options: list[str],
) -> None:
    """It used to ask "Approve anyway?" on a terminal, and then refuse whatever the answer."""
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("asked a question it must not"))
    assert cli_main(["approve", REQUEST, *options]) == 1
    err = capsys.readouterr().err
    assert f"clausewall approve {REQUEST} --full" in err and "not approved" in err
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
    payload = approval_payload_of(_record(True), "alice", "2026-12-01T15:01:00Z", BUNDLE)
    assert verify(PINNED, "alice", payload, signature) is None  # the bundle and nonce shown


PINNED = load_keys_file((ROOT / "policies" / "engineers.pub.yaml").read_bytes())
STAGING = {"resource": "Environment::prod-checkout", "environment": "staging-checkout"}


@pytest.mark.parametrize(
    ("forged", "why"),
    [
        (STAGING, "is not the environment shown"),  # staging shown, prod signed
        ({"environment": None}, "is not the environment shown"),  # prod signed, platform shown
        ({"args_sha256": "a" * 64}, "do not hash to the args_sha256"),  # other args signed
        ({"evaluated_as": None, "evaluated_because": None}, "read here it is drop_database"),
        ({"evaluated_because": "a SELECT"}, "says it evaluates the call as"),  # why: not so
        ({"args": '{"env":"prod-checkout","sql":"SELECT 1"}'}, "do not hash"),  # other SQL
        ({"args": "[1]", "args_sha256": sha256_json([1])}, "do not hash"),  # not an object
    ],
)
def test_a_record_whose_signed_fields_are_not_what_was_shown_is_not_signed(
    gateway: _Recorder, capsys: pytest.CaptureFixture[str], forged: dict[str, object], why: str
) -> None:
    """A gateway (or a man in the middle) that shows one call and asks for a signature over
    another: the CLI checks what it signs against what it showed, and refuses."""
    gateway.forged = forged
    assert cli_main(["approve", REQUEST, "--yes", "--full"]) == 1
    err = capsys.readouterr().err
    assert why in err and "nothing approved" in err
    assert [path for path, _ in gateway.sent] == ["/pending"]


def test_unreadable_sql_shown_is_not_signed(
    gateway: _Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    args = {"env": "prod-checkout", "sql": "SELECT 1; DROP TABLE x"}
    gateway.forged = {
        "tool": "db_query",
        "args": json.dumps(args),
        "args_sha256": sha256_json(args),
    }
    assert cli_main(["approve", REQUEST, "--yes", "--full"]) == 1
    assert "cannot be read here" in capsys.readouterr().err


def test_an_approved_write_is_signed_only_if_the_engineers_own_copy_approves_it(
    gateway: _Recorder,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    args = {"env": "prod-checkout", "sql": "DELETE FROM carts WHERE cart_id = 7"}
    gateway.forged = {
        "args": json.dumps(args),
        "args_sha256": sha256_json(args),
        "evaluated_as": None,
        "evaluated_because": None,
    }
    assert cli_main(["approve", REQUEST, "--yes", "--full"]) == 0
    monkeypatch.setenv("CLAUSEWALL_POLICIES", str(tmp_path))  # no statements.yaml there
    assert cli_main(["approve", REQUEST, "--yes", "--full"]) == 1
    assert "read here it is drop_database" in capsys.readouterr().err
    (tmp_path / "statements.yaml").write_text("{", encoding="utf-8")
    assert cli_main(["approve", REQUEST, "--yes", "--full"]) == 1
    assert "cannot read statements.yaml" in capsys.readouterr().err


def test_elevate_signs_the_agents_session_as_the_gateway_names_it(
    gateway: _Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["elevate", "agent"]) == 0
    assert [path for path, _ in gateway.sent] == ["/pending", "/elevations"]
    assert gateway.sent[0][1] == {"agent": "agent"}
    signature = gateway.sent[1][1]["signature"]
    payload = elevation_payload(
        agent="agent",
        session_id=SESSION,
        engineer="alice",
        bundle_sha256=BUNDLE,
        signed_at="2026-12-01T15:01:00Z",
    )
    assert verify(PINNED, "alice", payload, signature) is None
    assert SESSION in capsys.readouterr().out


def test_elevate_refuses_a_lookup_for_another_agent(
    gateway: _Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = gateway.post

    def other(path: str, payload: Mapping[str, object]) -> tuple[int, object]:
        status, body = original(path, payload)
        return status, ({**body, "agent": "other"} if isinstance(body, dict) else body)

    monkeypatch.setattr(gateway, "post", other)
    assert cli_main(["elevate", "agent"]) == 1
    assert "nothing elevated" in capsys.readouterr().err
    assert [path for path, _ in gateway.sent] == ["/pending"]


@pytest.mark.parametrize(
    ("url", "insecure", "ok"),
    [
        ("https://gw.example", False, True),
        ("http://127.0.0.1:8100", False, True),
        ("http://localhost:8100", False, True),
        ("http://[::1]:8100", False, True),
        ("http://gateway:8100", False, True),  # the compose service
        ("http://gw.example:8100", False, False),
        ("http://gw.example:8100", True, True),
        ("ftp://127.0.0.1", True, False),
        ("127.0.0.1:8100", False, False),
    ],
)
def test_the_token_goes_only_over_https_or_to_a_local_gateway(
    url: str, insecure: bool, ok: bool
) -> None:
    assert (url_problem(url, insecure) is None) is ok


def test_a_plain_http_remote_gateway_gets_nothing(
    gateway: _Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    for command in (["pending"], ["approve", REQUEST, "--yes"], ["elevate", "agent"]):
        assert cli_main([*command, "--url", "http://gw.example:8100"]) == 1
    assert gateway.sent == [] and "--insecure-http" in capsys.readouterr().err


@pytest.mark.parametrize(("answer", "approved"), [("y", True), ("n", False), ("", False)])
def test_on_a_terminal_a_call_shown_whole_is_asked_about(
    gateway: _Recorder, monkeypatch: pytest.MonkeyPatch, answer: str, approved: bool
) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: answer)
    assert cli_main(["approve", REQUEST, "--full"]) == (0 if approved else 1)
    paths = [path for path, _ in gateway.sent]
    assert paths == (["/pending", "/approvals"] if approved else ["/pending"])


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
    out, err = capsys.readouterr()
    assert "--full shows one request" in err and out == ""
    assert gateway.sent == []
