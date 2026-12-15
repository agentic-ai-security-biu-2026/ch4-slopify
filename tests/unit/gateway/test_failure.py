"""Fail-closed outcomes are recorded, not swallowed (council round 8): the exception class and a
short message go to stderr; an audit line may carry the class only."""

import json
from pathlib import Path

import pytest

from clausewall.bundle import load_bundle
from clausewall.canonical import sha256_json
from clausewall.gateway import failure
from clausewall.gateway.pending import read_tiers

DEMO = Path(__file__).resolve().parents[3] / "build" / "demo-bundle"


def test_kind_is_the_class_name() -> None:
    assert failure.kind(ConnectionRefusedError("x")) == "ConnectionRefusedError"


def test_describe_cuts_long_messages_and_escapes_controls() -> None:
    assert failure.describe(ValueError("")) == "ValueError"
    assert failure.describe(ValueError("a\x1bb")) == "ValueError: a\\x1bb"
    long = failure.describe(OSError("x" * 500))
    assert long.startswith("OSError: xxx") and long.endswith("…")
    assert len(long) == len("OSError: ") + failure.MESSAGE_CHARS


def test_report_is_one_stderr_line(capsys: pytest.CaptureFixture[str]) -> None:
    failure.report("preflight of get_health", TimeoutError("timed out"))
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "clausewall gateway: preflight of get_health failed closed: TimeoutError: timed out\n"
    )


def test_unreadable_tiers_are_empty_and_say_why(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pin = sha256_json(json.loads((DEMO / "manifest.json").read_bytes()))
    bundle = load_bundle(DEMO, pin)
    assert read_tiers(DEMO, bundle)  # the real bundle: tiers, nothing said
    assert capsys.readouterr().err == ""
    assert read_tiers(tmp_path / "gone", bundle) == {}
    err = capsys.readouterr().err
    assert "reading tiers from" in err and "failed closed: FileNotFoundError" in err
