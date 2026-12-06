"""Paired confidence bounds for distinct cases with a binary result per arm."""

from __future__ import annotations

import math

EXACT_DISCORDANCE_95 = "exact_discordance_95_v1"
HOEFFDING_95 = "hoeffding_95_v1"


def _exact_lower(events: int, pairs: int) -> float:
    if not events:
        return 0.0
    # Two marginal intervals with two tails each. Bonferroni guarantees
    # simultaneous coverage of at least 95%, without assuming independence.
    tail = 0.05 / 4
    coefficients = [(k, math.comb(pairs, k)) for k in range(events, pairs + 1)]
    low, high = 0.0, 1.0
    for _ in range(56):
        mid = (low + high) / 2
        probability = math.fsum(
            coefficient * mid**k * (1 - mid) ** (pairs - k) for k, coefficient in coefficients
        )
        if probability < tail:
            low = mid
        else:
            high = mid
    return low


def exact_discordance_interval_95(
    candidate_only: int, baseline_only: int, pairs: int
) -> list[float]:
    """Combine exact binomial bounds for the two discordant outcomes."""
    return [
        _exact_lower(candidate_only, pairs) + _exact_lower(pairs - baseline_only, pairs) - 1,
        1 - _exact_lower(pairs - candidate_only, pairs) - _exact_lower(baseline_only, pairs),
    ]
