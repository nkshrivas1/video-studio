"""
Per-model token pricing table (USD per 1M tokens) for accurate cost tracking.

Values reflect low-cost published tiers and can be overridden via env if pricing changes.
Local providers (Ollama, deterministic rule engine) always report $0.00.
"""

from __future__ import annotations

# (input_usd_per_1m, output_usd_per_1m)
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    # Google Gemini Flash family
    "gemini-3.5-flash-lite": (0.10, 0.40),
    "gemini-flash-lite-latest": (0.10, 0.40),
    "gemini-3.8-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.0-flash-lite": (0.075, 0.30),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-1.5-flash": (0.075, 0.30),
    "gemini-flash-latest": (0.30, 2.50),
    # OpenAI lightweight models
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
}


def estimate_cost_usd(
    provider: str,
    model: str,
    *,
    tokens_in: int = 0,
    tokens_out: int = 0,
    total_tokens: int = 0,
) -> float:
    prov = (provider or "").strip().lower()
    if prov in {"local", "ollama", "off", ""}:
        return 0.0

    mod = (model or "").strip().lower()
    rate_in, rate_out = (0.30, 0.60)
    for key, pair in MODEL_PRICING_PER_1M.items():
        if key in mod:
            rate_in, rate_out = pair
            break
    else:
        if "lite" in mod or "nano" in mod:
            rate_in, rate_out = (0.10, 0.40)
        elif "gemini" in mod:
            rate_in, rate_out = (0.30, 1.20)
        elif "gpt-4o-mini" in mod:
            rate_in, rate_out = (0.15, 0.60)

    if tokens_in > 0 or tokens_out > 0:
        cost = (tokens_in / 1_000_000.0) * rate_in + (tokens_out / 1_000_000.0) * rate_out
        return round(cost, 6)

    if total_tokens > 0:
        # Assume typical transcript director ratio: ~75% prompt input, ~25% JSON output
        est_in = total_tokens * 0.75
        est_out = total_tokens * 0.25
        return round((est_in / 1_000_000.0) * rate_in + (est_out / 1_000_000.0) * rate_out, 6)
    return 0.0
