"""Recognizing rate-limit and usage-limit failures in CLI output (spec §9.2)."""

from __future__ import annotations

import re
from collections.abc import Iterable


def matches_rate_limit(output: str, patterns: Iterable[str]) -> bool:
    """Whether failure text matches a rate-limit pattern.

    Pass only a failed run's stderr and the CLI's own error text, never the answer or the event
    stream: `rate[ _-]?limit` matches any thread that mentions rate limits.
    """
    return any(re.search(pattern, output, re.IGNORECASE) for pattern in patterns)
