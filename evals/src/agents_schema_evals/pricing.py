"""Token prices for the cost estimate. USD per million tokens; cache reads at 10% of input, cache writes at 125%.

These are list prices for prompts up to 100K tokens, recorded here so a run can stop at a budget. They are an
estimate: the billing console is the source of truth.
"""
from __future__ import annotations

from typing import Any

PRICES = {  # model id -> (input, output)
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-opus-5-6": (4.00, 20.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


def estimate_cost(agent: str, record: dict[str, Any]) -> float:
    if not agent.startswith("claude:"):
        return 0.0
    model = agent.split(":", 1)[1]
    if model not in PRICES:
        raise SystemExit(f"no price recorded for {model}; add it to pricing.PRICES so the budget can be enforced")
    price_in, price_out = PRICES[model]
    return (
        record.get("input_tokens", 0) * price_in
        + record.get("cache_read_tokens", 0) * price_in * 0.10
        + record.get("cache_write_tokens", 0) * price_in * 1.25
        + record.get("output_tokens", 0) * price_out
    ) / 1_000_000
