"""The runbook sentence shown under a refusal, only if it is the sentence that was signed.

The compiled bundle's manifest records, for every rule, the sha256 of the runbook sentence it
was compiled from (``rules.<id>.source.sha256``). The viewer reads the runbook, splits it exactly
as the compiler does, and keeps a sentence only when its hash is that one: an edited working copy
shows "differs from the signed bundle", never a sentence nobody signed. A decision line shows the
sentences only if it was made under this bundle (its ``bundle_sha256`` is this manifest's hash).
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from clausewall.bundle import MANIFEST
from clausewall.canonical import CanonicalJsonError, sha256_hex, sha256_json
from clausewall.compiler.clauses import ClauseError, split_clauses

MAX_TEXT = 240
MAX_MANIFEST_BYTES = 1024 * 1024
NO_BUNDLE = "no signed bundle to check the sentence against"
OTHER_BUNDLE = "decided under a different bundle than the one this view reads"
NOT_A_RULE = "not a rule in the signed bundle"
DIFFERS = "runbook sentence differs from the signed bundle"
NOT_IN_RUNBOOK = "sentence not in the runbook file"


@dataclass(frozen=True)
class SignedSentences:
    """Clause id -> (sentence, None) if signed, else (None, why); for one bundle hash."""

    bundle_sha256: str | None = None
    by_clause: Mapping[str, tuple[str | None, str | None]] = field(default_factory=dict)

    def lookup(self, clause_id: str, bundle_sha256: object) -> tuple[str | None, str | None]:
        if self.bundle_sha256 is None:
            return None, NO_BUNDLE
        if bundle_sha256 != self.bundle_sha256:
            return None, OTHER_BUNDLE
        return self.by_clause.get(clause_id, (None, NOT_A_RULE))


NONE = SignedSentences()


def _manifest(bundle: Path) -> Mapping[str, object] | None:
    try:
        raw = (bundle / MANIFEST).read_bytes()[: MAX_MANIFEST_BYTES + 1]
        value = json.loads(raw) if len(raw) <= MAX_MANIFEST_BYTES else None
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def _runbook(path: Path | None) -> Mapping[str, str]:
    """Clause id -> whitespace-normalized sentence, split exactly as the compiler splits."""
    if path is None:
        return {}
    try:
        text = path.read_text(encoding="utf-8")
        return {c.id: c.text for c in split_clauses(text, path.name)}
    except (OSError, UnicodeDecodeError, ClauseError):
        return {}


def _signed_hash(rule: object) -> str | None:
    source = rule.get("source") if isinstance(rule, dict) else None
    digest = source.get("sha256") if isinstance(source, dict) else None
    return digest if isinstance(digest, str) else None


def _entry(signed: str | None, sentence: str | None) -> tuple[str | None, str | None]:
    if sentence is None:
        return None, NOT_IN_RUNBOOK
    if signed is None or sha256_hex(sentence.encode("utf-8")) != signed:
        return None, DIFFERS
    return sentence[:MAX_TEXT], None


def load_signed_sentences(runbook: Path | None, bundle: Path | None) -> SignedSentences:
    """The runbook sentences the bundle at ``bundle`` signed; none if it cannot be read."""
    manifest = _manifest(bundle) if bundle is not None else None
    rules = manifest.get("rules") if manifest is not None else None
    if manifest is None or not isinstance(rules, dict):
        return NONE
    try:
        bundle_sha256 = sha256_json(manifest)
    except (CanonicalJsonError, RecursionError):
        return NONE
    sentences = _runbook(runbook)
    by_clause = {
        str(cid): _entry(_signed_hash(rule), sentences.get(str(cid))) for cid, rule in rules.items()
    }
    return SignedSentences(bundle_sha256, by_clause)
