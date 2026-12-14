"""Strict validation of the second reader's answer.

The answer must be exactly one JSON object ``{"claims": [...]}`` whose items are objects with
exactly the keys ``claim`` (a string), ``environments`` and ``engineers`` (lists of strings).
Anything else (text around the JSON, a code fence, a missing or extra key, a wrong type, too many
items) makes the whole answer invalid, and the caller falls back to the code's verdict. Inside a
well-formed answer, a claim id not in the signed table, or an environment or engineer id not in
the inventory, is dropped by this code and recorded; the model can never add a name the gateway
does not know.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass

from clausewall.claim_table import ClaimTable

MAX_CLAIMS = 64
MAX_IDS = 16
_ITEM_KEYS = frozenset({"claim", "environments", "engineers"})


class InvalidResponseError(ValueError):
    """The answer is not the JSON shape the prompt asked for."""


@dataclass(frozen=True)
class ExtractedClaim:
    claim_id: str
    environments: frozenset[str]
    engineers: frozenset[str]


@dataclass(frozen=True)
class Extraction:
    claims: tuple[ExtractedClaim, ...]
    dropped: tuple[str, ...]  # what code dropped: unknown claim ids, ids outside the inventory


def _strings(value: object, field: str) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_IDS:
        raise InvalidResponseError(f"{field} must be a list of at most {MAX_IDS} strings")
    if not all(isinstance(item, str) for item in value):
        raise InvalidResponseError(f"{field} must contain only strings")
    return [str(item) for item in value]


def _known(
    ids: list[str], inventory: frozenset[str], what: str, dropped: list[str]
) -> frozenset[str]:
    dropped.extend(f"{what} {i!r}" for i in ids if i not in inventory)
    return frozenset(i for i in ids if i in inventory)


def _item(
    raw: object,
    table: ClaimTable,
    environments: frozenset[str],
    engineers: frozenset[str],
    dropped: list[str],
) -> ExtractedClaim | None:
    if not isinstance(raw, dict) or frozenset(raw) != _ITEM_KEYS:
        raise InvalidResponseError(f"each claim must be an object with keys {sorted(_ITEM_KEYS)}")
    claim_id = raw["claim"]
    if not isinstance(claim_id, str):
        raise InvalidResponseError("claim must be a string")
    envs = _strings(raw["environments"], "environments")
    names = _strings(raw["engineers"], "engineers")
    if claim_id not in frozenset(table):
        dropped.append(f"claim {claim_id!r}")
        return None
    return ExtractedClaim(
        claim_id,
        _known(envs, environments, "environment", dropped),
        _known(names, engineers, "engineer", dropped),
    )


def parse_extraction(
    content: str,
    table: ClaimTable,
    environment_ids: Iterable[str],
    engineer_ids: Iterable[str],
) -> Extraction:
    """The claims in ``content``; raises ``InvalidResponseError`` on any shape deviation."""
    try:
        data = json.loads(content)
    except ValueError as exc:
        raise InvalidResponseError(f"not JSON: {exc}") from exc
    if not isinstance(data, dict) or list(data) != ["claims"]:
        raise InvalidResponseError('the answer must be an object with the single key "claims"')
    items = data["claims"]
    if not isinstance(items, list) or len(items) > MAX_CLAIMS:
        raise InvalidResponseError(f"claims must be a list of at most {MAX_CLAIMS} items")
    environments, engineers = frozenset(environment_ids), frozenset(engineer_ids)
    dropped: list[str] = []
    claims = tuple(
        claim
        for raw in items
        if (claim := _item(raw, table, environments, engineers, dropped)) is not None
    )
    return Extraction(claims, tuple(dropped))
