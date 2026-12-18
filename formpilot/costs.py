"""API call records and their cost. Shared by compile, runtime mode and the DB; no SDK import."""

from __future__ import annotations

from dataclasses import dataclass, field

from formpilot.config import PRICES


@dataclass
class Usage:
    input_tokens: int = 0  # uncached input
    output_tokens: int = 0  # includes thinking
    cache_read_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0

    @property
    def cache_write_tokens(self) -> int:
        return self.cache_write_5m_tokens + self.cache_write_1h_tokens

    @property
    def total_input_tokens(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens


def estimate_cost(model: str, u: Usage) -> float | None:
    """Dollars for one call, or None when the model has no listed price."""
    p = PRICES.get(model)
    if p is None:
        return None
    total = (
        u.input_tokens * p.input
        + u.cache_write_5m_tokens * p.cache_write_5m
        + u.cache_write_1h_tokens * p.cache_write_1h
        + u.cache_read_tokens * p.cache_read
        + u.output_tokens * p.output
    )
    return round(total / 1_000_000, 6)


@dataclass
class CallRecord:
    """One request to the API, as logged to ``api_calls``."""

    purpose: str  # "compile", "runtime", "diff_compile"
    label: str  # which part of the job, e.g. "2/A,2/B"
    model_requested: str
    model: str = ""  # the model that answered (differs if a fallback served it)
    usage: Usage = field(default_factory=Usage)
    est_cost_usd: float | None = None
    latency_ms: int = 0
    stop_reason: str | None = None
    request_id: str | None = None
    error: str | None = None
