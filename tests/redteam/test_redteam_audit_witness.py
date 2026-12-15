"""R7 against a separate witness: the attacker owns the gateway's host (both files, the receipt
key and the gateway's own key) but not the witness's. Real witness over HTTP on 127.0.0.1."""

import json
import socket
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from clausewall.auditcheck import WitnessEvidence, check_log
from clausewall.cli import main as cli_main
from clausewall.gateway import anchor as anchors
from clausewall.gateway.app import open_gateway
from clausewall.gateway.audit import ADOPT_ENV, AuditError, scan_log
from clausewall.gateway.config import load_config
from clausewall.signed_link import encode_key, new_nonce
from clausewall.signing import sign
from clausewall.witness.client import WitnessClient, request
from clausewall.witness.protocol import WitnessError, checkpoint_payload

from ..witness_lab import GATEWAY_KEY, WITNESS_PUBLIC, RunningWitness, running_witness
from .conftest import DEMO_BUNDLE, KEY, PROD, STAGING, Rig, StartRig

pytestmark = pytest.mark.redteam
EVIDENCE = DEMO_BUNDLE.with_name(DEMO_BUNDLE.name + ".evidence")
UNAVAILABLE = (500, "audit_unavailable")


@pytest.fixture
def witness(tmp_path: Path) -> Iterator[RunningWitness]:
    with running_witness(tmp_path / "witness-host" / "store.jsonl") as running:
        yield running


@pytest.fixture
def night(rigs: StartRig, witness: RunningWitness) -> Rig:
    rig = rigs(**witness.env)
    _work(rig)
    return rig


def _work(rig: Rig) -> None:
    session = rig.session()
    for _ in range(3):
        assert rig.tool(session, "get_health", STAGING)[0] == 200


def _cut_both(rig: Rig, keep: int) -> None:
    """Roll the log back to ``keep`` lines and re-sign its anchors with the receipt key."""
    rig.audit_path.write_bytes(
        b"".join(rig.audit_path.read_bytes().splitlines(keepends=True)[:keep])
    )
    heads = [str(line["hash"]) for line in scan_log(rig.audit_path, KEY).lines]
    forged = anchors.Anchor(keep, heads[-1] if heads else anchors.GENESIS, anchors.now_text(), None)
    path = anchors.default_anchor_path(rig.audit_path)
    path.write_bytes(anchors.anchor_bytes(forged, KEY.encode()))


def _restart(rig: Rig) -> None:
    open_gateway(load_config(rig.config_env))


def _reason(reply: tuple[int, Mapping[str, object]]) -> tuple[int, object]:
    return reply[0], reply[1].get("reason") or reply[1].get("error")


# --- rolling back ---------------------------------------------------------------------------


def test_r7__cutting_both_files_with_every_key_is_refused(night: Rig) -> None:
    _cut_both(night, 3)
    without = {k: v for k, v in night.config_env.items() if "WITNESS" not in k}
    without.pop("CLAUSEWALL_GATEWAY_KEY_FILE")
    with pytest.raises(AuditError, match=r"the log has 3 lines; the witness signed \d+"):
        _restart(night)
    open_gateway(load_config(without))  # the same files with no witness: nothing notices


@pytest.mark.parametrize("how", ["deleted", "emptied"])
def test_r7__both_files_gone_is_refused_whatever_the_operator_declares(
    night: Rig, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUSEWALL_AUDIT_INIT", "1")
    monkeypatch.setenv(ADOPT_ENV, "1")
    for path in (night.audit_path, anchors.default_anchor_path(night.audit_path)):
        if how == "deleted":
            path.unlink()
        else:
            path.write_bytes(b"")
    with pytest.raises(AuditError, match="rolled back or deleted"):
        _restart(night)


def test_r7__a_rewritten_history_as_long_as_the_real_one_is_refused(
    night: Rig, rigs: StartRig
) -> None:
    other = rigs()  # no witness: the attacker's own forgery, under the same receipt key
    for _ in range(3):
        _work(other)
    for name in (night.audit_path, anchors.default_anchor_path(night.audit_path)):
        name.write_bytes((other.audit_path.parent / name.name).read_bytes())
    with pytest.raises(AuditError, match="replaced by another history"):
        _restart(night)


def test_r7__an_honest_restart_continues(night: Rig, witness: RunningWitness) -> None:
    again = night.restart()
    _work(again)
    again.deps.audit.checkpoint()  # type: ignore[attr-defined]
    newest = WitnessClient(witness.settings).latest()
    assert newest.line_count == len(again.lines())


def test_r7__the_commands_catch_the_rollback_too(
    night: Rig,
    witness: RunningWitness,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUSEWALL_RECEIPT_KEY", KEY)
    options = ["--witness", witness.url, "--witness-key", encode_key(WITNESS_PUBLIC)]
    check = ["audit", "check", str(night.audit_path), "--bundle", str(DEMO_BUNDLE)]
    verify = ["audit", "verify", str(night.audit_path)]
    assert cli_main([*verify, *options]) == 0
    assert "NO WITNESS" not in capsys.readouterr().out
    _cut_both(night, 3)
    assert cli_main(verify) == 0  # the files agree with each other ...
    assert "!!! NO WITNESS" in capsys.readouterr().out  # ... and it says what that is worth
    assert cli_main([*verify, *options]) == 1
    assert "FAILED against the witness: the log has 3 lines" in capsys.readouterr().out
    assert cli_main([*check, *options]) == 1
    assert "rolled back or deleted" in capsys.readouterr().out


# --- before the side effect -------------------------------------------------------------------


def test_r7__the_receipt_comes_before_the_side_effect(
    rigs: StartRig, witness: RunningWitness
) -> None:
    rig = rigs(**witness.env)
    session = rig.session()
    seen: list[int] = []
    honest = rig.deps.backend

    def watching(tool: str, args: Mapping[str, object]) -> object:
        seen.append(WitnessClient(witness.settings).latest().line_count)
        return honest(tool, args)

    rig.deps = replace(rig.deps, backend=watching)  # type: ignore[arg-type]
    rig.tool(session, "get_health", STAGING)
    allow = next(line for line in rig.lines() if line["tool"] == "get_health")
    assert seen == [int(str(allow["seq"])) + 1]


def test_r7__witness_down_means_nothing_runs_and_the_log_stays_honest(
    rigs: StartRig, witness: RunningWitness, tmp_path: Path
) -> None:
    rig = rigs(**witness.env)
    session = rig.session()
    ran: list[str] = []
    honest = rig.deps.backend

    def counting(tool: str, args: Mapping[str, object]) -> object:
        ran.append(tool)
        return honest(tool, args)

    rig.deps = replace(rig.deps, backend=counting)  # type: ignore[arg-type]
    port = witness.server.server_address[1]
    witness.stop()
    assert _reason(rig.tool(session, "get_health", STAGING)) == UNAVAILABLE
    assert ran == []
    assert rig.tool(session, "delete_environment", PROD)[0] == 403  # a refusal needs no receipt
    last = [line for line in rig.lines() if line["event"] == "result"][-1]
    assert (last["ok"], last["error"]) == (False, "witness_unavailable")
    with pytest.raises(AuditError, match="against its witness"):
        _restart(rig)
    with running_witness(witness.store_path, port):  # back again: the gap is sent, work resumes
        assert rig.tool(session, "get_health", STAGING)[0] == 200
        assert ran == ["get_health"]
        rig.deps.audit.checkpoint()  # type: ignore[attr-defined]
        nonce = new_nonce()
        _, raw = request("GET", f"{witness.url}/latest?log_id=clausewall&nonce={nonce}", None, 2)
    evidence = WitnessEvidence(raw, WITNESS_PUBLIC, "clausewall", nonce)
    report = check_log(
        rig.audit_path, KEY.encode(), DEMO_BUNDLE, EVIDENCE,
        anchors.default_anchor_path(rig.audit_path), evidence,
    )  # fmt: skip
    assert report.ok, report.violations


def test_r7__a_silent_witness_costs_a_short_timeout(
    rigs: StartRig, witness: RunningWitness
) -> None:
    rig = rigs(**witness.env)
    session = rig.session()
    port = witness.server.server_address[1]
    witness.stop()
    with closing(socket.create_server(("127.0.0.1", port))):  # accepts, never answers
        started = time.monotonic()
        assert _reason(rig.tool(session, "get_health", STAGING)) == UNAVAILABLE
        assert time.monotonic() - started < 4


# --- forged and replayed receipts -------------------------------------------------------------

Forge = Callable[[bytes], tuple[int, bytes]]


@pytest.fixture
def man_in_the_middle(witness: RunningWitness) -> Iterator[Callable[[Forge], str]]:
    """A server between the gateway and the witness that answers checkpoints as it likes."""
    started: list[HTTPServer] = []

    def start(forge: Forge) -> str:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def _answer(self, status: int, raw: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                self._answer(*request("GET", witness.url + self.path, None, 2))

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                self._answer(*forge(body))

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        started.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server in started:
        server.shutdown()
        server.server_close()


def _forge(witness: RunningWitness, how: str) -> Forge:
    first: list[bytes] = []

    def forge(body: bytes) -> tuple[int, bytes]:
        _, raw = request("POST", f"{witness.url}/checkpoint", body, 2)
        first.append(raw)
        if how == "replayed":
            return 200, first[0]
        record = json.loads(raw)
        if how == "edited":
            record["statement"]["witnessed_at"] = "2030-01-01T00:00:00Z"
        elif how == "wrong key":
            record["signature"] = sign(GATEWAY_KEY, record["statement"])
        elif how == "unsigned":
            record.pop("signature")
        return 200, json.dumps(record).encode()

    return forge


@pytest.mark.parametrize("how", ["replayed", "edited", "wrong key", "unsigned"])
def test_r7__a_forged_receipt_counts_as_none(
    rigs: StartRig,
    witness: RunningWitness,
    man_in_the_middle: Callable[[Forge], str],
    how: str,
) -> None:
    url = man_in_the_middle(_forge(witness, how))
    env = {**witness.env, "CLAUSEWALL_WITNESS_URL": url}
    rig = rigs(**env)
    replies = [rig.post("/sessions", {}) for _ in range(2)]  # the first answer may be genuine
    assert replies[-1][0] == 500
    assert rig.slopify()["destructive_ops"] == 0


def test_r7__a_replayed_answer_at_start_is_refused(
    night: Rig, witness: RunningWitness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The attacker recorded the witness's answer from when the log was short."""
    old = witness.store.latest("clausewall", new_nonce())
    monkeypatch.setattr("clausewall.witness.client.fetch_latest", lambda *_: old)
    with pytest.raises(AuditError, match="replayed"):
        _restart(night)


def test_r7__a_checkpoint_needs_the_gateways_key_and_a_known_log(
    night: Rig, witness: RunningWitness
) -> None:
    lines = night.lines()
    for log_id, key, want in (
        ("clausewall", None, "bad_signature"),
        ("another-log", GATEWAY_KEY, "unknown_log"),
    ):
        payload = checkpoint_payload(log_id, new_nonce(), lines)
        signature = {"alg": "ed25519", "value": "AAAA"} if key is None else sign(key, payload)
        body = json.dumps({"checkpoint": payload, "signature": signature}).encode()
        status, raw = request("POST", f"{witness.url}/checkpoint", body, 2)
        assert (status, json.loads(raw)["error"]) == (403, want)


def test_r7__the_witness_has_no_way_to_forget(night: Rig, witness: RunningWitness) -> None:
    before = witness.store_path.read_bytes()
    for method, path in (
        ("DELETE", "/latest"), ("PUT", "/checkpoint"), ("POST", "/reset"), ("POST", "/latest"),
    ):  # fmt: skip
        assert request(method, witness.url + path, b"{}", 2)[0] in (404, 501)
    assert witness.store_path.read_bytes() == before


# --- two gateways, many callers ---------------------------------------------------------------


def test_r7__two_gateways_under_one_log_id_cannot_fork_it(
    rigs: StartRig, witness: RunningWitness
) -> None:
    first = rigs(**witness.env)
    _work(first)
    with pytest.raises(AuditError, match="rolled back or deleted"):
        rigs(**witness.env)  # another file, the same log id
    twin = first.restart()  # the same file, opened twice in this process
    _work(twin)
    assert first.post("/sessions", {})[0] == 500  # the file moved under it


def test_r7__concurrent_calls_all_get_their_receipt(
    rigs: StartRig, witness: RunningWitness
) -> None:
    rig = rigs(**witness.env)
    session = rig.session()
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: rig.tool(session, "get_health", STAGING), range(40)))
    assert {status for status, _ in replies} == {200}
    rig.deps.audit.checkpoint()  # type: ignore[attr-defined]
    lines = rig.lines()
    assert WitnessClient(witness.settings).latest().line_count == len(lines)
    signed = {
        json.loads(raw)["statement"]["line_count"]
        for raw in witness.store_path.read_bytes().splitlines()
    }
    allows = {
        int(str(line["seq"])) + 1
        for line in lines
        if line["event"] == "decision" and line["decision"] == "allow"
    }
    assert allows <= signed


def test_r7__the_witness_refuses_a_shorter_log_and_a_fork(
    night: Rig, witness: RunningWitness
) -> None:
    client = WitnessClient(witness.settings)
    night.deps.audit.checkpoint()  # type: ignore[attr-defined]
    lines = night.lines()
    with pytest.raises(WitnessError, match="backwards"):
        client.submit(lines[:-1])
    client.submit(lines)  # the same again is only a retry


def test_r7__residual_lines_after_the_last_receipt_can_be_cut(night: Rig) -> None:
    """The honest remainder: the result line after the last allowed call has no receipt yet."""
    anchors.default_anchor_path(night.audit_path)
    _cut_both(night, len(night.lines()) - 1)
    _restart(night)
