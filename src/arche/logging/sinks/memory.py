"""In-memory ring buffer, mainly for tests and diagnostics."""

from __future__ import annotations

from collections import deque
from typing import Unpack

from arche.logging.models import LogRecord
from arche.logging.sinks.base import BaseSink, SinkOptions


class MemorySink(BaseSink):
    def __init__(self, maxlen: int | None = 1000, **options: Unpack[SinkOptions]) -> None:
        super().__init__(**options)
        self._records: deque[LogRecord] = deque(maxlen=maxlen)

    def _write(self, record: LogRecord) -> None:
        self._records.append(record)

    @property
    def records(self) -> list[LogRecord]:
        with self._lock:
            return list(self._records)

    def messages(self) -> list[str]:
        return [r.message for r in self.records]

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def __len__(self) -> int:
        return len(self._records)
