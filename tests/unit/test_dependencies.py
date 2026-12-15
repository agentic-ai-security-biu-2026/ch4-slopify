"""One source of truth for runtime versions: the exact pins in pyproject.toml.

The Dockerfile reads them from pyproject.toml rather than repeating them, and the environment the
suite runs in must carry exactly those versions; either drifting fails here.
"""

import re
import subprocess
import sys
import tomllib
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = ROOT / "pyproject.toml"
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
PROJECT = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([0-9][0-9A-Za-z.+!-]*)$")


def _pins() -> dict[str, str]:
    pins = {}
    for requirement in PROJECT["dependencies"]:
        match = PIN.fullmatch(requirement)
        assert match, f"{requirement!r} is not an exact '==' pin"
        pins[match[1]] = match[2]
    return pins


def test_every_runtime_dependency_is_an_exact_pin() -> None:
    assert _pins()


def test_the_test_environment_runs_the_pinned_versions() -> None:
    installed = {name: version(name) for name in _pins()}
    assert installed == _pins(), "re-run `make setup` (or update the pins)"


def test_the_dockerfile_installs_exactly_the_pyproject_pins() -> None:
    """Run the Dockerfile's own extraction command against this pyproject.toml."""
    command = re.search(r"python -c '([^']*)' > (\S+)", DOCKERFILE)
    assert command, "the Dockerfile no longer derives its requirements from pyproject.toml"
    copied = re.search(r"^COPY pyproject\.toml (\S+)$", DOCKERFILE, re.MULTILINE)
    assert copied and copied[1] in command[1]
    script = command[1].replace(copied[1], PYPROJECT.as_posix())
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert out.stdout.splitlines() == PROJECT["dependencies"]
    assert f"pip install -r {command[2]}" in DOCKERFILE


def test_the_dockerfile_pins_no_version_of_its_own() -> None:
    installs = [line for line in DOCKERFILE.splitlines() if "pip install" in line]
    assert installs and not any(re.search(r"\w==\d", line) for line in installs)


def test_the_base_image_satisfies_requires_python() -> None:
    base = re.search(r"^FROM \S*python:(\d+)\.(\d+)", DOCKERFILE, re.MULTILINE)
    floor = re.fullmatch(r">=(\d+)\.(\d+)", PROJECT["requires-python"])
    assert base and floor
    assert (int(base[1]), int(base[2])) >= (int(floor[1]), int(floor[2]))


def test_the_live_extra_is_an_exact_pin_and_never_a_runtime_dependency() -> None:
    live = PROJECT["optional-dependencies"]["live"]
    assert live and all(PIN.fullmatch(r) for r in live)
    names = {PIN.fullmatch(r)[1].lower() for r in live}  # type: ignore[index]
    assert "anthropic" in names
    assert not names & {name.lower() for name in _pins()}
    assert "anthropic" not in DOCKERFILE.lower()
    assert ".[" not in DOCKERFILE  # the image installs no extra, live included


def test_only_the_claude_adapter_imports_the_sdk() -> None:
    importers = sorted(
        p.relative_to(ROOT).as_posix()
        for package in ("clausewall", "slopify", "agent")
        for p in (ROOT / package).rglob("*.py")
        if re.search(r"^\s*(import|from)\s+anthropic\b", p.read_text(encoding="utf-8"), re.M)
    )
    assert importers == ["clausewall/llm/claude_model.py"]
