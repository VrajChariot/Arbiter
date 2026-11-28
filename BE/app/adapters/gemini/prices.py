"""USD prices per 1M tokens for the models in Settings (Gemini API, Paid tier, standard).

Source: https://aistudio.google.com/docs/pricing (read 2026-11-28). Grounding with Google
Search, context caching and batch pricing are not modelled: the app uses none of them.
Unknown models have no price, so their cost is `None` and totals skip them.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime


@dataclass(frozen=True)
class Price:
    input_per_m: float
    output_per_m: float
    until: date | None = None  # last day this price applies; None = open-ended


# Ordered by time: the first step whose `until` is not yet past applies.
PRICES: dict[str, tuple[Price, ...]] = {
    "gemini-3.5-flash-lite": (Price(0.30, 2.50),),
    "gemini-3.8-flash": (
        Price(0.75, 3.75, until=date(2026, 12, 31)),
        Price(1.50, 7.50),
    ),
    "gemini-4-neon": (Price(3.00, 15.00),),
    # Decision endpoint: input tokens only, no output tokens.
    "gemini-decision-1": (Price(0.10, 0.0),),
}


def price_for(model: str, on: date) -> Price | None:
    for step in PRICES.get(model, ()):
        if step.until is None or on <= step.until:
            return step
    return None


def cost_usd(
    model: str, input_tokens: int, output_tokens: int, *, on: date | None = None
) -> float | None:
    """Cost of one call in USD, or `None` when the model has no price."""
    day = on or datetime.now(UTC).date()
    price = price_for(model, day)
    if price is None:
        return None
    total = input_tokens * price.input_per_m + output_tokens * price.output_per_m
    return round(total / 1_000_000, 10)
