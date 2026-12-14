"""Credentials for a human-run: an optional git-ignored ``.env.live`` (``KEY=value`` lines). Only
the known credential names are read, empty values are skipped (an empty line in the file never
hides a key already set in the shell), and a value already in the environment wins. Values are
never printed."""

import os
from pathlib import Path

KNOWN = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "TF_API_KEY", "TF_BASE_URL")
# Claude needs nothing here: the SDK's zero-arg client resolves ANTHROPIC_API_KEY, then
# ANTHROPIC_AUTH_TOKEN, then the browser sign-in profile written by `ant auth login`. A machine
# with none of them fails on the first request with a recorded `authentication` error.
REQUIRED: dict[str, tuple[tuple[str, ...], ...]] = {
    "claude": (),
    "openai": (("TF_API_KEY",), ("TF_BASE_URL",)),
    "fake": (),
}


def load_env_file(path: Path) -> list[str]:
    """Set unset known variables from ``path``; returns the names it set (never the values)."""
    if not path.is_file():
        return []
    loaded = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.removeprefix("export ").partition("=")
        name, value = name.strip(), value.strip().strip("'\"")
        if name in KNOWN and value and not os.environ.get(name):
            os.environ[name] = value
            loaded.append(name)
    return loaded


def missing_credentials(provider: str) -> str | None:
    """One clear line naming what is missing, or None."""
    for alternatives in REQUIRED.get(provider, ()):
        if not any(os.environ.get(name) for name in alternatives):
            names = " or ".join(alternatives)
            return f"missing {names} for provider {provider} (set it, or put it in .env.live)"
    return None
