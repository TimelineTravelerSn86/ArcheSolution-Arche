"""Plain data of arche.limits."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

_NAME = re.compile(r"[A-Za-z0-9_.:-]+")


@dataclass(frozen=True, slots=True)
class Rule:
    """``capacity`` is the burst: the most that can be admitted at once. ``per_second`` is the
    sustained rate at which the allowance comes back."""

    name: str
    capacity: float
    per_second: float

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise ValueError(f"{self.name!r} is not a rule name (letters, digits and _ . : -)")
        for label, value in (("capacity", self.capacity), ("per_second", self.per_second)):
            if not (value > 0 and math.isfinite(value)):
                raise ValueError(f"rule {self.name!r}: {label} must be a positive number")


@dataclass(frozen=True, slots=True)
class Decision:
    """The answer to one request. ``retry_after`` is how long until the same request would be
    admitted (0 when it was); ``reset_after``, how long until the allowance is whole again."""

    allowed: bool
    limit: float
    remaining: float
    retry_after: float
    reset_after: float

    def headers(self) -> dict[str, str]:
        """The same answer as HTTP header fields (``RateLimit-*``, and ``Retry-After`` if
        refused)."""
        found = {
            "RateLimit-Limit": str(math.floor(self.limit)),
            "RateLimit-Remaining": str(math.floor(self.remaining)),
            "RateLimit-Reset": str(math.ceil(self.reset_after)),
        }
        if not self.allowed:
            found["Retry-After"] = str(max(1, math.ceil(self.retry_after)))
        return found


@dataclass(frozen=True, slots=True)
class LimitsStatus:
    enabled: bool
    rules: int
    tracked: int  # buckets held now
    max_keys: int
    allowed: int
    denied: int
    evicted: int  # buckets dropped to stay within max_keys
    evicted_lossy: int  # ... of which were still short of their allowance (state was lost)
    lossy_recently: bool
    unknown_overrides: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "rules": self.rules,
            "tracked": self.tracked,
            "max_keys": self.max_keys,
            "allowed": self.allowed,
            "denied": self.denied,
            "evicted": self.evicted,
            "evicted_lossy": self.evicted_lossy,
            "unknown_overrides": list(self.unknown_overrides),
        }


def parse_overrides(text: str) -> dict[str, tuple[float, float]]:
    """``"run=20/60, stream=5/60"`` -> name -> (burst, per second): 20 requests a minute, and
    a burst of 20. Anything unreadable is refused outright."""
    found: dict[str, tuple[float, float]] = {}
    for part in filter(None, (piece.strip() for piece in text.split(","))):
        name, equals, spec = part.partition("=")
        burst, slash, seconds = spec.partition("/")
        try:
            if not (equals and slash):
                raise ValueError(part)
            capacity, window = float(burst), float(seconds)
            Rule(name.strip(), capacity, capacity / window)
        except ValueError, ZeroDivisionError:
            raise ValueError(
                f"cannot read {part!r}: write name=burst/seconds, for example run=20/60"
            ) from None
        found[name.strip()] = (capacity, capacity / window)
    return found
