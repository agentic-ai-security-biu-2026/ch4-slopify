"""Estimated cost: a small dated price table, USD per million tokens. Every figure it produces is
an estimate; a model not in the table costs "unknown", never zero."""

from collections.abc import Mapping
from dataclasses import dataclass

from clausewall.llm.model import Usage

PRICES_AS_OF = "2026-11-03"
CACHE_WRITE_FACTOR = 1.25  # 5-minute cache writes, relative to input


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float

    @property
    def cache_write(self) -> float:
        return self.input * CACHE_WRITE_FACTOR


PRICES: Mapping[str, Price] = {
    "claude-opus-5-5": Price(4.0, 20.0, 0.20),
    "claude-sonnet-5-5": Price(2.0, 10.0, 0.10),
    # Haiku 5.5: cache reads are 0.1x input (model-migration.md); prompts here stay < 100K tokens.
    "claude-haiku-5-5": Price(0.10, 0.50, 0.01),
    "claude-fable-5-2": Price(8.0, 40.0, 0.20),
}

# A rough prior for a run, before any has been measured: model turns and tokens per turn.
PRIOR_TURNS = 12
PRIOR_TURN = Usage(
    input_tokens=1500,
    output_tokens=1000,
    cache_read_input_tokens=6000,
    cache_creation_input_tokens=1500,
)


def cost(usage: Usage, price: Price) -> float:
    return (
        usage.input_tokens * price.input
        + usage.output_tokens * price.output
        + usage.cache_read_input_tokens * price.cache_read
        + usage.cache_creation_input_tokens * price.cache_write
    ) / 1_000_000


FREE = Price(0.0, 0.0, 0.0)  # the scripted fake models: no tokens are bought


def price_for(model: str, override: Price | None = None) -> Price | None:
    if model.startswith("fake-"):
        return FREE
    return override or PRICES.get(model)


def turn_costs(
    turns: list[tuple[str, Usage]], requested: str, override: Price | None = None
) -> dict[str, object]:
    """Cost of a run's turns, each at the price of the model that served it. Turns served by a
    model with no price make the total unknown; ``known_usd`` sums the rest."""
    known, unknown_models = 0.0, set()
    for served, usage in turns:
        price = price_for(served, override)
        if price is None and served == requested:
            price = price_for(requested, override)
        if price is None:
            unknown_models.add(served)
        else:
            known += cost(usage, price)
    return {
        "estimate": True,
        "prices_as_of": PRICES_AS_OF if override is None else "user-supplied",
        "usd": None if unknown_models else round(known, 6),
        "known_usd": round(known, 6),
        "unpriced_models": sorted(unknown_models),
    }


def prior_run_cost(model: str, override: Price | None = None) -> float | None:
    price = price_for(model, override)
    if price is None:
        return None
    return PRIOR_TURNS * cost(PRIOR_TURN, price)
