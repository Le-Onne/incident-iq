"""List prices, used to estimate what a run costs and to enforce MAX_COST_USD.

Estimates only: your invoice is the authority. Prices are USD per million tokens, from
https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-18).
"""

from __future__ import annotations

from typing import NamedTuple


class Price(NamedTuple):
    input: float
    output: float
    cache_read: float
    cache_write: float  # 5-minute cache


PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(4.00, 20.00, 0.20, 5.00),
    "claude-fable-5-2": Price(8.00, 40.00, 0.20, 10.00),
    "claude-sonnet-5-5": Price(2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": Price(0.10, 0.50, 0.01, 0.125),
}
# Haiku 5.5 charges more for a request whose whole prompt (cache included) is over 100K tokens.
LONG_PROMPT_TOKENS = 100_000
LONG_PROMPT_PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(0.50, 2.50, 0.05, 0.625),
}


def request_cost(model: str, uncached_input: int, output: int, cache_read: int = 0, cache_write: int = 0
                 ) -> float | None:
    """Cost of one request in USD, or None for a model without a known price."""
    price = PRICES.get(model)
    if price is None:
        return None
    if uncached_input + cache_read + cache_write > LONG_PROMPT_TOKENS and model in LONG_PROMPT_PRICES:
        price = LONG_PROMPT_PRICES[model]
    return (uncached_input * price.input + output * price.output + cache_read * price.cache_read
            + cache_write * price.cache_write) / 1e6
