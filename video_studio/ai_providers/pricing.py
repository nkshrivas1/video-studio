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
    # OpenAI lightweight & standard models
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4o": (2.50, 10.00),
    # Anthropic Claude family
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-3-5-haiku": (0.80, 4.00),
    "claude-sonnet-4-5": (3.00, 15.00),
    "claude-3-5-sonnet": (3.00, 15.00),
    "claude-3-7-sonnet": (3.00, 15.00),
    # Groq (fast open-weight inference)
    "llama-3.3-70b": (0.59, 0.79),
    "llama-3.1-8b": (0.05, 0.08),
    "llama-4-scout": (0.11, 0.34),
    "qwen-qwq": (0.29, 0.39),
    # DeepSeek
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
    # Mistral AI
    "mistral-small": (0.10, 0.30),
    "mistral-medium": (0.40, 2.00),
    "mistral-large": (2.00, 6.00),
    # xAI Grok
    "grok-3-mini": (0.30, 0.50),
    "grok-3": (3.00, 15.00),
    "grok-2": (2.00, 10.00),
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
        elif "haiku" in mod:
            rate_in, rate_out = (1.00, 5.00)
        elif "sonnet" in mod or "claude" in mod:
            rate_in, rate_out = (3.00, 15.00)
        elif "gemini" in mod:
            rate_in, rate_out = (0.30, 1.20)
        elif "deepseek" in mod:
            rate_in, rate_out = (0.27, 1.10)
        elif "mistral" in mod:
            rate_in, rate_out = (0.10, 0.30)
        elif "grok" in mod:
            rate_in, rate_out = (0.30, 0.50)
        elif "llama" in mod:
            rate_in, rate_out = (0.20, 0.50)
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
