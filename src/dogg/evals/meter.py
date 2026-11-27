"""Usage per suite run: calls, tokens, and their cost at the providers' published API rates.

Dan runs both CLIs on subscriptions, so what a run "costs" him says nothing about the models.
Each call's tokens are priced at the model's list rate instead: input, cache reads, cache writes
and output apart. The Claude CLI's own `total_cost_usd` (API-priced too) is kept beside it as a
check. A model with no rate below is reported in tokens only.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from dogg.backends.base import Backend, BackendRequest, BackendResponse


@dataclass(frozen=True)
class Rate:
    """USD per 1M tokens, standard tier, short context."""

    input: float
    cache_read: float
    cache_write: float
    output: float


# Read 2026-11-23 (Opus 5.5, gpt-6.1-sol) and 2026-11-27 (the rest), from
# platform.claude.com/docs/en/about-claude/pricing and developers.openai.com/api/docs/pricing
# (Standard tier, short context). Anthropic cache writes are the 5-minute rate (1.25x input);
# OpenAI's are the 30-minute rate. Haiku 5.5 is at its rate for prompts up to 100K tokens.
RATES = {
    "claude-opus-5-5": Rate(input=4.00, cache_read=0.20, cache_write=5.00, output=20.00),
    "claude-sonnet-5-5": Rate(input=2.00, cache_read=0.10, cache_write=2.50, output=10.00),
    "claude-haiku-5-5": Rate(input=0.10, cache_read=0.01, cache_write=0.125, output=0.50),
    "gpt-6.1-sol": Rate(input=2.00, cache_read=0.10, cache_write=2.50, output=10.00),
    "gpt-6.2-sol": Rate(input=2.00, cache_read=0.10, cache_write=2.50, output=10.00),
    "gpt-6.1-terra": Rate(input=1.00, cache_read=0.05, cache_write=1.25, output=5.00),
    "gpt-6-luna": Rate(input=0.10, cache_read=0.01, cache_write=0.125, output=0.50),
}


def priced(rate: Rate, response: BackendResponse) -> float:
    """One call's cost at `rate`. `tokens_in` includes the cached parts, priced apart."""
    read = response.tokens_cache_read or 0
    write = response.tokens_cache_write or 0
    fresh = max((response.tokens_in or 0) - read - write, 0)
    per_token = (
        fresh * rate.input
        + read * rate.cache_read
        + write * rate.cache_write
        + (response.tokens_out or 0) * rate.output
    )
    return per_token / 1_000_000


class Metered(Backend):
    """Wraps a backend and adds up what each call it answered used."""

    def __init__(self, inner: Backend) -> None:
        self.inner = inner
        self.name = inner.name
        self.family = inner.family
        self._lock = threading.Lock()
        self.calls = 0
        self.models: set[str] = set()
        self.tokens_in = 0
        self.tokens_cache_read = 0
        self.tokens_out = 0
        self.list_cost = 0.0
        self.unpriced = 0  # calls whose model has no rate
        self.reported_cost = 0.0
        self.reported = 0  # calls whose CLI reported a cost

    def call(self, request: BackendRequest) -> BackendResponse:
        response = self.inner.call(request)
        rate = RATES.get(response.model or "")
        with self._lock:
            self.calls += 1
            if response.model:
                self.models.add(response.model)
            self.tokens_in += response.tokens_in or 0
            self.tokens_cache_read += response.tokens_cache_read or 0
            self.tokens_out += response.tokens_out or 0
            if rate is None:
                self.unpriced += 1
            else:
                self.list_cost += priced(rate, response)
            if response.cost_usd is not None:
                self.reported += 1
                self.reported_cost += response.cost_usd
        return response

    def metrics(self) -> dict[str, Any]:
        """Totals for the suite's metrics. A cost is given only when every call has one, so a
        partial sum never reads as the whole run's."""
        result: dict[str, Any] = {
            "llm_calls": self.calls,
            "models": ", ".join(sorted(self.models)),
            "tokens_in": self.tokens_in,
            "tokens_cache_read": self.tokens_cache_read,
            "tokens_out": self.tokens_out,
        }
        if self.calls and not self.unpriced:
            result["cost_usd_at_api_rates"] = round(self.list_cost, 4)
        if self.calls and self.reported == self.calls:
            result["cost_usd_cli_reported"] = round(self.reported_cost, 4)
        return result
