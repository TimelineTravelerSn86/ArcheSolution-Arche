"""How long to wait between attempts."""

from __future__ import annotations

import random
from collections.abc import Callable

from arche.pool.protocols import BackoffStrategy

Rng = Callable[[], float]


def _jittered(delay: float, jitter: float, rng: Rng) -> float:
    """``delay`` spread by up to +-``jitter`` (a fraction), never below zero."""
    if jitter <= 0:
        return delay
    return max(0.0, delay * (1.0 + jitter * (2.0 * rng() - 1.0)))


class FixedBackoff:
    def __init__(self, delay: float, *, jitter: float = 0.0, rng: Rng = random.random) -> None:
        self._delay, self._jitter, self._rng = delay, jitter, rng

    def delay(self, attempt: int) -> float:
        return _jittered(self._delay, self._jitter, self._rng)


class ExponentialBackoff:
    """``base * factor ** (attempt - 1)``, capped at ``maximum``, then jittered."""

    def __init__(
        self,
        base: float,
        maximum: float,
        *,
        factor: float = 2.0,
        jitter: float = 0.0,
        rng: Rng = random.random,
    ) -> None:
        self._base, self._max, self._factor = base, maximum, factor
        self._jitter, self._rng = jitter, rng

    def delay(self, attempt: int) -> float:
        exponent = max(0, attempt - 1)
        try:
            raw = self._base * self._factor**exponent
        except OverflowError:
            raw = self._max
        return _jittered(min(self._max, raw), self._jitter, self._rng)


def make_backoff(
    kind: str, base: float, maximum: float, jitter: float, rng: Rng = random.random
) -> BackoffStrategy:
    if kind == "fixed":
        return FixedBackoff(base, jitter=jitter, rng=rng)
    return ExponentialBackoff(base, maximum, jitter=jitter, rng=rng)
