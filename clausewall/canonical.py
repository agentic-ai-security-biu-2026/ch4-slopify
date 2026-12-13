"""Canonical encodings shared by the gateway, compiler and Slopify: JSON, sha256 and time.

JSON (docs/CONTRACTS.md section 10): sorted keys, no whitespace, ASCII-escaped, UTF-8 bytes.
Floats and non-string dict keys are rejected so every hash is reproducible across languages.
Time (section 4): whole seconds in UTC, written ``YYYY-MM-DDTHH:MM:SSZ``.
"""

import hashlib
import json
from datetime import UTC, datetime

UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class CanonicalJsonError(ValueError):
    """The value cannot be canonicalized (float, non-string key or non-JSON type)."""


def _check(value: object, path: str) -> None:
    if value is None or isinstance(value, bool | int | str):
        return
    if isinstance(value, float):
        raise CanonicalJsonError(f"float not allowed at {path}: {value!r}")
    if isinstance(value, list | tuple):
        for index, item in enumerate(value):
            _check(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalJsonError(f"non-string key at {path}: {key!r}")
            _check(item, f"{path}.{key}")
        return
    raise CanonicalJsonError(f"unsupported type at {path}: {type(value).__name__}")


def canonical_json(obj: object) -> bytes:
    """Serialize ``obj`` to canonical JSON bytes, or raise CanonicalJsonError."""
    _check(obj, "$")
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return text.encode("utf-8")


def sha256_hex(data: bytes) -> str:
    """Lowercase hex sha256 of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_json(obj: object) -> str:
    """Lowercase hex sha256 of the canonical JSON of ``obj``."""
    return sha256_hex(canonical_json(obj))


def utc_text(moment: datetime) -> str:
    """``moment`` as ``YYYY-MM-DDTHH:MM:SSZ``; a naive datetime is refused, never guessed."""
    if moment.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return moment.astimezone(UTC).strftime(UTC_FORMAT)


def parse_utc_text(text: str) -> datetime:
    """The inverse of ``utc_text``; raises ValueError on anything else."""
    return datetime.strptime(text, UTC_FORMAT).replace(tzinfo=UTC)
