"""Spend cap, as in the project's live runs: every figure is an estimate from a dated price table,
an unpriced model is refused (never counted as free), and a call is refused before it is sent
when this run's spend plus the call's worst case would pass ``--max-usd``.

Prices are the project's own: ``clausewall.llm.pricing`` for Claude models, the second reader's
table (``clausewall.second_reader.client``) for the OpenAI-compatible models it already priced.
Worst case of a call: its prompt at two characters a token, plus ``max_tokens`` of output.
"""

from dataclasses import dataclass

from clausewall.llm.model import Usage
from clausewall.llm.pricing import PRICES as CLAUDE_PRICES
from clausewall.second_reader.client import CHARS_PER_TOKEN_WORST
from clausewall.second_reader.client import PRICES as OPENAI_PRICES


@dataclass(frozen=True)
class Rate:
    input: float  # USD per million tokens
    output: float


class BudgetError(RuntimeError):
    """The next call could pass the cap, or the model has no price."""


def rate_for(provider: str, model: str) -> Rate | None:
    if provider == "fake" or model.startswith("fake-"):
        return Rate(0.0, 0.0)
    if provider == "claude" and model in CLAUDE_PRICES:
        price = CLAUDE_PRICES[model]
        return Rate(price.input, price.output)
    if provider == "openai" and model in OPENAI_PRICES:
        price2 = OPENAI_PRICES[model]
        return Rate(price2.input, price2.output)
    return None


def usage_usd(usage: Usage, rate: Rate) -> float:
    """Cached and cache-write tokens are counted at the full input price: an upper estimate."""
    tokens_in = (
        usage.input_tokens + usage.cache_read_input_tokens + usage.cache_creation_input_tokens
    )
    return (tokens_in * rate.input + usage.output_tokens * rate.output) / 1_000_000


class Budget:
    def __init__(self, rate: Rate, max_usd: float, max_output_tokens: int) -> None:
        if max_usd < 0:
            raise BudgetError("--max-usd must not be negative")
        self.rate, self.max_usd, self.max_output_tokens = rate, max_usd, max_output_tokens
        self.spent = 0.0

    def worst_usd(self, prompt_chars: int) -> float:
        tokens_in = prompt_chars / CHARS_PER_TOKEN_WORST
        return (tokens_in * self.rate.input + self.max_output_tokens * self.rate.output) / 1e6

    def reserve(self, prompt_chars: int) -> None:
        worst = self.worst_usd(prompt_chars)
        if self.spent + worst > self.max_usd:
            raise BudgetError(
                f"the next model call could cost up to ${worst:.4f}; with ${self.spent:.4f} spent "
                f"it could pass --max-usd {self.max_usd}"
            )

    def settle(self, usage: Usage) -> None:
        self.spent += usage_usd(usage, self.rate)
