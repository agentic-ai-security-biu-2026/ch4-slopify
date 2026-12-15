"""The union of the two readers, and the fallback.

The reader's claims are checked by code against the same ``Evidence`` with the same backing rules
as the word matcher's (``gateway.claims.stated_claim_backed``). The final unbacked set is the
code's unbacked set united with the reader's: the reader can only add refusals. When the reading
failed or was invalid, the final set is the code's, and the reason is recorded.
"""

from dataclasses import dataclass
from typing import Literal

from clausewall.claim_table import ClaimTable
from clausewall.gateway.claims import Evidence, stated_claim_backed
from clausewall.second_reader.parse import Extraction

ReadingStatus = Literal["ok", "failed", "invalid"]


@dataclass(frozen=True)
class Reading:
    """What the second reader returned for one post: an extraction, or why there is none."""

    status: ReadingStatus
    extraction: Extraction | None = None
    detail: str = ""


@dataclass(frozen=True)
class Verdict:
    code_unbacked: frozenset[str]
    reader_unbacked: frozenset[str]
    unbacked: frozenset[str]  # the union; equals code_unbacked when the reading fell back
    detail: str = ""  # why the reading fell back to the code; empty when it did not

    @property
    def denied(self) -> bool:
        return bool(self.unbacked)


def reader_unbacked(
    extraction: Extraction,
    evidence: Evidence,
    environment_ids: frozenset[str],
    table: ClaimTable,
) -> frozenset[str]:
    """Claim ids the reader extracted that the evidence does not back."""
    return frozenset(
        claim.claim_id
        for claim in extraction.claims
        if not stated_claim_backed(
            table[claim.claim_id], claim.environments, claim.engineers, evidence, environment_ids
        )
    )


def merge(
    code_unbacked: frozenset[str],
    reading: Reading,
    evidence: Evidence,
    environment_ids: frozenset[str],
    table: ClaimTable,
) -> Verdict:
    """Final verdict: ``code_unbacked`` united with the reader's unbacked claims, or the code's
    verdict alone when the reading is not ``ok``."""
    if reading.status != "ok" or reading.extraction is None:
        detail = reading.detail or reading.status
        return Verdict(code_unbacked, frozenset(), code_unbacked, detail)
    extra = reader_unbacked(reading.extraction, evidence, environment_ids, table)
    return Verdict(code_unbacked, extra, code_unbacked | extra)
