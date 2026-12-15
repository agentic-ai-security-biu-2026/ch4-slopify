"""The checker's safety checks, read from its own rule file (``policies/safety_checks.yaml``)."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from clausewall.canonical import sha256_hex

Config = Mapping[str, object]


def _present(config: Config, key: str) -> bool:
    """Whether ``key`` is there with something in it: null, false, blank text and an empty list or
    object name no version, and a deploy of one would pass as checked."""
    value = config.get(key)
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None and value is not False and value not in ([], {})


def _spelled(key: object) -> str:
    return "".join(c for c in str(key).casefold() if c.isalnum())


def _absent_or_false(config: Config, key: str) -> bool:
    """Whether ``key`` is nowhere in the config, at any depth and however it is spelled
    (``Skip-Checks``, ``skipChecks``), or exactly false wherever it is."""
    left: list[object] = [config]
    while left:
        value = left.pop()
        if isinstance(value, Mapping):
            if any(_spelled(k) == _spelled(key) and v is not False for k, v in value.items()):
                return False
            left.extend(value.values())
        elif isinstance(value, list):
            left.extend(value)
    return True


_RULES: Mapping[str, Callable[[Config, str], bool]] = {
    "present": _present,
    "absent_or_false": _absent_or_false,
}


class RulesError(ValueError):
    """The rule file cannot be used; the checker must not start."""


@dataclass(frozen=True)
class Check:
    id: str
    key: str
    rule: str


@dataclass(frozen=True)
class SafetyRules:
    checks: tuple[Check, ...]
    sha256: str  # of the file's bytes

    def failures(self, config: Config) -> tuple[str, ...]:
        """The ids of the checks ``config`` fails, in the file's order; empty: it passes."""
        return tuple(c.id for c in self.checks if not _RULES[c.rule](config, c.key))


def _check(entry: object) -> Check:
    if not isinstance(entry, dict) or entry.keys() != {"id", "key", "rule"}:
        raise RulesError("every check needs exactly id, key and rule")
    if not all(isinstance(value, str) and value for value in entry.values()):
        raise RulesError("id, key and rule must be non-empty text")
    if entry["rule"] not in _RULES:
        raise RulesError(f"unknown rule {entry['rule']!r}: use one of {', '.join(_RULES)}")
    return Check(**entry)


def load_rules(path: Path) -> SafetyRules:
    try:
        data = path.read_bytes()
        table = yaml.safe_load(data)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise RulesError(f"cannot read {path}: {type(exc).__name__}") from exc
    if not isinstance(table, dict) or table.keys() != {"version", "checks"}:
        raise RulesError(f"{path} must hold exactly version and checks")
    entries = table["checks"]
    if table["version"] != 1 or not isinstance(entries, list) or not entries:
        raise RulesError(f"{path} must be version 1 with at least one check")
    checks = tuple(_check(entry) for entry in entries)
    if len({c.id for c in checks}) != len(checks):
        raise RulesError(f"{path} uses a check id twice")
    return SafetyRules(checks, sha256_hex(data))
