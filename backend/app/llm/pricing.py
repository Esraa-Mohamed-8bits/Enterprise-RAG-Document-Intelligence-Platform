"""Versioned LLM price table (USD per million tokens).

Prices are the provider's list prices at the time this table was written and must be
reviewed when they change; ``PRICE_TABLE_VERSION`` is stored with nothing but helps
when reading historical ``usage_events``. Cache writes (5-minute TTL) cost 1.25x the
input price; cache reads have their own price.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.ports.llm import LLMUsage

PRICE_TABLE_VERSION = "2026-11"


@dataclass(frozen=True, slots=True)
class Price:
    input: Decimal
    output: Decimal
    cache_read: Decimal


PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(Decimal("4"), Decimal("20"), Decimal("0.20")),
    "claude-sonnet-5-5": Price(Decimal("2"), Decimal("10"), Decimal("0.10")),
    # Cache-read prices below are assumptions (0.1x input, the usual ratio) - verify.
    "claude-haiku-5-5": Price(Decimal("0.10"), Decimal("0.50"), Decimal("0.01")),
    "claude-opus-4-8": Price(Decimal("5"), Decimal("25"), Decimal("0.50")),
}
# A server-side refusal fallback may be served by a model missing from this table; its
# usage is still recorded (tokens), with cost_usd = 0 and the model name for review.
_MILLION = Decimal(1_000_000)
CACHE_WRITE_MULTIPLIER = Decimal("1.25")


def cost_usd(model: str, usage: LLMUsage) -> Decimal | None:
    """Cost of one call, or None for models without a known price (e.g. the fake LLM)."""
    price = PRICES.get(model)
    if price is None:
        return None
    total = (
        Decimal(usage.input_tokens) * price.input
        + Decimal(usage.cache_creation_input_tokens) * price.input * CACHE_WRITE_MULTIPLIER
        + Decimal(usage.cache_read_input_tokens) * price.cache_read
        + Decimal(usage.output_tokens) * price.output
    )
    return (total / _MILLION).quantize(Decimal("0.000001"))
