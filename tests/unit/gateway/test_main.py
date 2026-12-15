"""``python -m clausewall.gateway``: argument parsing, refusals, and the declared first start
(residual R7: deleting the log and its anchors needs no key)."""

import json
from pathlib import Path

import pytest

from clausewall.canonical import sha256_json
from clausewall.checker.protocol import LAB_PUBLIC_KEY
from clausewall.filelock import hold
from clausewall.gateway import __main__ as entry
from clausewall.gateway import audit
from clausewall.gateway.audit import AuditError, AuditLog, first_start

from ...witness_lab import running_witness

ROOT = Path(__file__).resolve().parents[3]
BUNDLE = ROOT / "build" / "demo-bundle"
PIN = sha256_json(json.loads((BUNDLE / "manifest.json").read_bytes()))
KEY = "main-receipt-key-not-secret"


class _Server:
    """Stands in for the HTTP server: serving ends at once, as on Ctrl-C."""

    closed = False

    def serve_forever(self) -> None:
        raise KeyboardInterrupt

    def server_close(self) -> None:
        _Server.closed = True


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "audit" / "audit.jsonl"
    for name, value in {
        "CLAUSEWALL_TOKENS": json.dumps({"agent-token-main-0001": "Agent::agent"}),
        "CLAUSEWALL_BUNDLE": str(BUNDLE),
        "CLAUSEWALL_BUNDLE_SHA256": PIN,
        "CLAUSEWALL_RECEIPT_KEY": KEY,
        "CLAUSEWALL_AUDIT_PATH": str(log),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(audit.INIT_ENV, raising=False)
    monkeypatch.delenv("CLAUSEWALL_AUDIT_ANCHOR_PATH", raising=False)
    monkeypatch.delenv("CLAUSEWALL_WITNESS_URL", raising=False)
    monkeypatch.setattr(entry, "make_server", lambda *_: _Server())
    _Server.closed = False
    return log


def _anchors(log: Path) -> Path:
    return log.with_name(log.name + ".anchors")


def test_help_names_the_init_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        entry.main(["--help"])
    assert exited.value.code == 0
    assert "--init-audit" in capsys.readouterr().out


def test_an_unknown_argument_is_refused() -> None:
    with pytest.raises(SystemExit) as exited:
        entry.main(["--no-such-flag"])
    assert exited.value.code == 2


def test_bad_config_is_refused(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("CLAUSEWALL_RECEIPT_KEY")
    assert entry.main(["--init-audit"]) == entry.REFUSED
    err = capsys.readouterr().err
    assert err.startswith("clausewall gateway refused to start: CLAUSEWALL_RECEIPT_KEY is not set")
    assert not env.exists()  # nothing written


def test_a_missing_log_and_anchors_are_refused_without_init(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert entry.main([]) == entry.REFUSED
    err = capsys.readouterr().err
    assert "refused to start: no audit history:" in err
    assert f"--init-audit or {audit.INIT_ENV}=1" in err
    assert not env.exists() and not _anchors(env).exists()


def test_both_files_deleted_after_a_run_is_refused(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The R7 attack this round closes: no key needed, and the gateway used to start fresh."""
    assert entry.main(["--init-audit"]) == 0
    assert env.stat().st_size > 0 and _anchors(env).stat().st_size > 0
    env.unlink()
    _anchors(env).unlink()
    capsys.readouterr()
    assert entry.main([]) == entry.REFUSED
    assert "no audit history:" in capsys.readouterr().err
    env.write_bytes(b"")  # emptied rather than deleted: the same
    _anchors(env).write_bytes(b"")
    assert entry.main([]) == entry.REFUSED


def test_init_starts_a_new_history_and_says_so_loudly(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert entry.main(["--init-audit"]) == 0
    captured = capsys.readouterr()
    assert captured.err.startswith("!!! AUDIT INIT: started a NEW audit history at ")
    assert str(_anchors(env)) in captured.err
    assert "Clausewall gateway on http://127.0.0.1:8100, bundle ok" in captured.out
    assert _Server.closed
    assert len(env.read_bytes().splitlines()) == 1  # the bundle line


def test_the_init_variable_declares_it_too(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(audit.INIT_ENV, "yes")  # only "1"
    assert entry.main([]) == entry.REFUSED
    monkeypatch.setenv(audit.INIT_ENV, "1")
    assert entry.main([]) == 0
    assert "AUDIT INIT" in capsys.readouterr().err


def test_a_restart_needs_no_flag_and_init_on_history_is_quiet(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert entry.main(["--init-audit"]) == 0
    capsys.readouterr()
    assert entry.main([]) == 0
    assert "AUDIT INIT" not in capsys.readouterr().err
    assert entry.main(["--init-audit"]) == 0  # a log with content is never a first start
    assert "AUDIT INIT" not in capsys.readouterr().err
    assert len(env.read_bytes().splitlines()) == 3


def test_init_does_not_excuse_a_cut_log(env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert entry.main(["--init-audit"]) == 0
    assert entry.main([]) == 0
    env.write_bytes(b"")  # history emptied, anchors kept
    capsys.readouterr()
    assert entry.main(["--init-audit"]) == entry.REFUSED
    assert "is behind its anchors" in capsys.readouterr().err


def test_first_start_on_its_own(tmp_path: Path) -> None:
    log = tmp_path / "a.jsonl"
    with pytest.raises(AuditError, match="no audit history"):
        first_start(log, None, init=False)
    assert first_start(log, None, init=True) is True
    AuditLog(log, KEY)  # genesis anchor beside it
    assert first_start(log, None, init=False) is False
    elsewhere = tmp_path / "elsewhere.anchors"
    with pytest.raises(AuditError, match=str(elsewhere)):
        first_start(log, elsewhere, init=False)  # the log is empty and those anchors are missing


def test_a_gateway_without_a_witness_says_so_loudly(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert entry.main(["--init-audit"]) == 0
    assert "!!! NO AUDIT WITNESS" in capsys.readouterr().err


def test_a_gateway_says_when_nothing_or_a_lab_key_checks_the_backend(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert entry.main(["--init-audit"]) == 0
    assert "!!! NO CHECKER" in capsys.readouterr().err
    monkeypatch.setenv("CLAUSEWALL_CHECKER_URL", "http://127.0.0.1:1")
    assert entry.main([]) == entry.REFUSED  # half a configuration is not "no checker"
    assert "CLAUSEWALL_CHECKER_PUBKEY is not set" in capsys.readouterr().err
    monkeypatch.setenv("CLAUSEWALL_CHECKER_PUBKEY", LAB_PUBLIC_KEY)
    assert entry.main([]) == 0
    err = capsys.readouterr().err
    assert "NO CHECKER" not in err and "!!! LAB KEY for the checker" in err


def test_init_does_not_overrule_a_witness_that_knows_the_log(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Log and anchors deleted together, and the operator tricked into declaring a first start."""
    with running_witness(tmp_path / "witness" / "store.jsonl") as witness:
        for name, value in witness.env.items():
            monkeypatch.setenv(name, value)
        assert entry.main(["--init-audit"]) == 0
        err = capsys.readouterr().err
        assert "NO AUDIT WITNESS" not in err and "!!! LAB KEYS" in err
        env.unlink()
        _anchors(env).unlink()
        assert entry.main(["--init-audit"]) == entry.REFUSED
        assert "the log has 0 lines; the witness signed 1" in capsys.readouterr().err
    monkeypatch.delenv("CLAUSEWALL_WITNESS_PUBKEY")  # half a configuration is not "no witness"
    assert entry.main(["--init-audit"]) == entry.REFUSED
    assert "CLAUSEWALL_WITNESS_PUBKEY is not set" in capsys.readouterr().err


def test_a_second_gateway_on_the_same_log_is_refused(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with hold(env):
        assert entry.main(["--init-audit"]) == entry.REFUSED
    assert "another process is already writing" in capsys.readouterr().err
    assert not env.exists()
    assert entry.main(["--init-audit"]) == 0
