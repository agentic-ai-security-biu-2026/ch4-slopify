"""The type-narrowing checks that replaced production asserts: each fails with the module's own
error (never an AssertionError, which ``python -O`` would strip)."""

from pathlib import Path

import pytest

from clausewall.second_reader.client import (
    BudgetExceededError,
    Reader,
    ResponseCache,
    _reply_from,
)

UNPRICED = "no/such-model"


def test_a_reply_with_a_malformed_usage_counts_no_tokens() -> None:
    data = {"usage": ["not", "a", "dict"], "choices": [{"message": {"content": "ok"}}]}
    reply = _reply_from(data, 0.5)
    assert (reply.content, reply.input_tokens, reply.output_tokens) == ("ok", 0, 0)


def test_the_worst_case_cost_of_an_unpriced_model_is_refused(tmp_path: Path) -> None:
    reader = Reader(UNPRICED, ResponseCache(tmp_path / "c.json", UNPRICED), None)
    with pytest.raises(BudgetExceededError, match="no price"):
        reader._worst_usd({"messages": [], "max_tokens": 1})
