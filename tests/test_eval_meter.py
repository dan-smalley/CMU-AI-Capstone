"""The usage meter prices tokens at the providers' API rates (evals/meter.py)."""

from __future__ import annotations

import pytest

from dogg.backends.base import Backend, BackendRequest, BackendResponse
from dogg.evals.meter import RATES, Metered, priced


def test_cached_tokens_are_priced_apart() -> None:
    # 1M fresh input, 1M cache reads, 1M cache writes and 1M output on Opus 5.5.
    response = BackendResponse(
        output={}, model="claude-opus-5-5", tokens_in=3_000_000, tokens_out=1_000_000,
        tokens_cache_read=1_000_000, tokens_cache_write=1_000_000,
    )  # fmt: skip
    assert priced(RATES["claude-opus-5-5"], response) == pytest.approx(4 + 0.20 + 5 + 20)


class _Fixed(Backend):
    name, family = "fixed", None

    def __init__(self, response: BackendResponse) -> None:
        self.response = response

    def call(self, request: BackendRequest) -> BackendResponse:
        return self.response


def test_an_unknown_model_gets_no_cost() -> None:
    meter = Metered(_Fixed(BackendResponse(output={}, model="mystery", tokens_in=10)))
    meter.call(None)  # type: ignore[arg-type]
    metrics = meter.metrics()
    assert metrics["tokens_in"] == 10 and "cost_usd_at_api_rates" not in metrics


def test_codex_input_includes_its_cached_part() -> None:
    response = BackendResponse(
        output={}, model="gpt-6.1-sol", tokens_in=1_000_000, tokens_out=0,
        tokens_cache_read=400_000,
    )  # fmt: skip
    assert priced(RATES["gpt-6.1-sol"], response) == pytest.approx(0.6 * 2 + 0.4 * 0.10)


BENCHMARKED = (
    "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
    "gpt-6-luna", "gpt-6.1-sol", "gpt-6.1-terra",
)  # fmt: skip


@pytest.mark.parametrize("model", BENCHMARKED)
def test_every_benchmarked_model_has_a_rate(model: str) -> None:
    assert model in RATES


def test_haiku_is_priced_at_its_short_prompt_rate() -> None:
    response = BackendResponse(
        output={}, model="claude-haiku-5-5", tokens_in=1_000_000, tokens_out=1_000_000
    )
    assert priced(RATES["claude-haiku-5-5"], response) == pytest.approx(0.10 + 0.50)
