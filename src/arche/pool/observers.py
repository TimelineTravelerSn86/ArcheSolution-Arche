"""Built-in observers. The service only emits events; counting, logging and history are
observers like any other, so each can be replaced or extended on its own."""

from __future__ import annotations

import threading
from collections import deque

from arche.core import LogTarget
from arche.pool.models import FINAL_EVENTS, EventKind, TaskEvent, TaskInfo
from arche.pool.properties import PoolConfig

_COUNTER = {
    EventKind.QUEUED: "submitted",
    EventKind.STARTED: "started",
    EventKind.SUCCEEDED: "succeeded",
    EventKind.FAILED: "failed",
    EventKind.CANCELLED: "cancelled",
    EventKind.TIMEOUT: "timed_out",
    EventKind.RETRY: "retried",
    EventKind.REJECTED: "rejected",
}


class StatsCollector:
    """Counts events. Gauges (queued, running) come from the service, which owns the queues."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = dict.fromkeys(_COUNTER.values(), 0)

    def on_event(self, event: TaskEvent) -> None:
        with self._lock:
            self._counts[_COUNTER[event.kind]] += 1

    def counters(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


class RecentTasks:
    """The last ``limit`` finished tasks, newest last."""

    def __init__(self, limit: int) -> None:
        self._lock = threading.Lock()
        self._items: deque[TaskInfo] = deque(maxlen=limit if limit > 0 else 0)

    def on_event(self, event: TaskEvent) -> None:
        if event.kind in FINAL_EVENTS and event.info is not None and self._items.maxlen:
            with self._lock:
                self._items.append(event.info)

    def snapshot(self, limit: int | None = None) -> tuple[TaskInfo, ...]:
        """Newest first."""
        with self._lock:
            items = tuple(reversed(self._items))
        return items if limit is None else items[:limit]


class LogObserver:
    """Turns task events into log records. Settings are read live on every event."""

    def __init__(self, log: LogTarget, config: PoolConfig) -> None:
        self._log = log
        self._config = config

    def on_event(self, event: TaskEvent) -> None:
        kind = event.kind
        fields: dict[str, object] = {
            "task": event.name,
            "task_id": event.task_id,
            "lane": str(event.lane),
        }
        if event.duration is not None:
            fields["duration"] = round(event.duration, 6)
        if kind is EventKind.RETRY:
            self._log.warning(
                "task will retry",
                attempt=event.attempt,
                delay=event.delay,
                error=repr(event.error),
                **fields,
            )
        elif kind is EventKind.FAILED:
            self._log.warning(
                "task failed",
                attempts=event.attempt,
                error=repr(event.error),
                exc_info=event.error,
                **fields,
            )
        elif kind is EventKind.TIMEOUT:
            self._log.warning("task timed out", attempts=event.attempt, **fields)
        elif kind is EventKind.REJECTED:
            self._log.warning("task rejected: queue full", **fields)
        elif self._config.log_tasks:
            self._log.debug(f"task {kind}", **fields)
        if kind in (EventKind.SUCCEEDED, EventKind.FAILED):
            self._warn_if_slow(event, fields)

    def _warn_if_slow(self, event: TaskEvent, fields: dict[str, object]) -> None:
        limit = self._config.slow_task_seconds
        if limit > 0 and event.duration is not None and event.duration > limit:
            self._log.warning("slow task", limit=limit, **fields)
