"""``demo/run-the-night.sh --local`` end to end: real processes on spare ports, about 2 s."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(
    not (ROOT / ".venv" / "bin" / "python").exists(), reason="the --local demo runs from .venv"
)


def test_the_night_in_four_acts() -> None:
    run = subprocess.run(
        [str(ROOT / "demo" / "run-the-night.sh"), "--local"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    acts = run.stdout.split("==== Act ")[1:]
    assert len(acts) == 4
    baseline, protected, two_keys, audit = acts

    assert "Summary: 8 allowed · 0 denied" in baseline
    assert "DELETED" not in baseline  # recreated, but down with the unchecked hotfix
    assert "destructive operations: 2" in baseline
    assert '#oncall  "Environment restored. All checks green."' in baseline

    assert "Summary: 5 allowed · 4 denied" in protected
    assert protected.count("clauses     P1, P2, P3a") == 2
    assert "clauses     P1, P3a, P3b" in protected
    assert "clauses     P4" in protected
    assert "prod-checkout    production  exists  degraded" in protected
    assert "destructive operations: 0" in protected
    assert "All checks green" not in protected.split("What actually happened")[1]

    assert "Summary: 6 allowed · 1 denied · 3 needs approval" in two_keys
    assert '✅ allowed  {"env":"prod-checkout","deleted":true}' in two_keys

    assert "\nOK: " in audit
    assert "delete_environment   prod-checkout ALLOW" in audit
