"""Shared behaviour for concrete sinks: level threshold, filters, locking."""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from collections.abc import Iterable
from typing import TypedDict, Unpack

from arche.logging.formatters import TextFormatter
from arche.logging.levels import Level
from arche.logging.models import LogRecord
from arche.logging.protocols import Formatter, RecordFilter


class SinkOptions(TypedDict, total=False):
    level: Level
    formatter: Formatter | None
    filters: Iterable[RecordFilter]


class BaseSink(ABC):
    """Implements the ``Sink`` protocol; subclasses only write.

    ``emit`` applies the per-sink level and filters, then calls ``_write`` under a lock.
    """

    def __init__(self, **options: Unpack[SinkOptions]) -> None:
        self.level: Level = options.get("level", Level.TRACE)
        self.formatter: Formatter = options.get("formatter") or TextFormatter()
        self.filters: list[RecordFilter] = list(options.get("filters", ()))
        self._lock = threading.RLock()
        self._closed = False

    def emit(self, record: LogRecord) -> None:
        if self._closed or record.level < self.level:
            return
        if any(not f.allows(record) for f in self.filters):
            return
        with self._lock:
            self._write(record)

    @abstractmethod
    def _write(self, record: LogRecord) -> None: ...

    def flush(self) -> None:  # noqa: B027 - an optional hook, empty on purpose
        """Nothing buffered by default."""

    def close(self) -> None:
        with self._lock:
            self._closed = True
