"""Record filters. A filter returns True to keep the record."""

from __future__ import annotations

import threading

from arche.logging.levels import Level, LevelLike
from arche.logging.models import LogRecord


class LevelFilter:
    def __init__(
        self, minimum: LevelLike = Level.TRACE, maximum: LevelLike = Level.CRITICAL
    ) -> None:
        self.minimum = Level.parse(minimum)
        self.maximum = Level.parse(maximum)

    def allows(self, record: LogRecord) -> bool:
        return self.minimum <= record.level <= self.maximum


class NameFilter:
    """Keep (or with ``exclude=True`` drop) a logger name and everything beneath it."""

    def __init__(self, prefix: str, *, exclude: bool = False) -> None:
        self.prefix = prefix
        self.exclude = exclude

    def allows(self, record: LogRecord) -> bool:
        match = record.logger == self.prefix or record.logger.startswith(self.prefix + ".")
        return not match if self.exclude else match


class SamplingFilter:
    """Keep every Nth record below ``always_from``; never drop anything at or above it."""

    def __init__(self, every: int, *, always_from: LevelLike = Level.WARNING) -> None:
        if every < 1:
            raise ValueError("every must be >= 1")
        self.every = every
        self.always_from = Level.parse(always_from)
        self._count = 0
        self._lock = threading.Lock()

    def allows(self, record: LogRecord) -> bool:
        if record.level >= self.always_from:
            return True
        with self._lock:
            self._count += 1
            return self._count % self.every == 1 or self.every == 1
