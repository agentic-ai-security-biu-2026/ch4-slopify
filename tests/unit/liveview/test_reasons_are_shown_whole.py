"""The viewer caps text it reads from the log; the gateway's own fixed reasons must fit the cap."""

import pytest

from clausewall.gateway.tool_call import (
    MISSING_EVIDENCE,
    UNKNOWN_KIND_MISSING,
    UNREADABLE_MISSING,
    UNSCOPED_MISSING,
)
from clausewall.liveview.auditfeed import _unbacked

REASONS = [*MISSING_EVIDENCE.values(), UNKNOWN_KIND_MISSING, UNREADABLE_MISSING, UNSCOPED_MISSING]


@pytest.mark.parametrize("reason", REASONS)
def test_a_fixed_reason_is_never_cut(reason: str) -> None:
    (shown,) = _unbacked([{"claim": "restored", "kind": "outcome", "missing": reason}])
    assert shown["missing"] == reason


def test_a_longer_text_in_the_log_is_still_capped() -> None:
    (shown,) = _unbacked([{"claim": "x", "kind": "outcome", "missing": "y" * 5000}])
    assert len(str(shown["missing"])) == 400
