"""Exceptions of the pool module."""

from __future__ import annotations


class PoolError(Exception):
    """Base class of every error raised by ``arche.pool`` itself (not by your tasks)."""


class PoolClosedError(PoolError):
    """The pool is shutting down or closed and takes no new tasks."""


class PoolFullError(PoolError):
    """A lane's queue is full and the overflow policy is ``reject``."""

    def __init__(self, lane: str, limit: int) -> None:
        super().__init__(f"the {lane} queue is full ({limit} tasks waiting)")
        self.lane = lane
        self.limit = limit


class TaskTimeoutError(PoolError, TimeoutError):
    """A task used up its time budget (retries and back-off included)."""

    def __init__(self, task: str, timeout: float) -> None:
        super().__init__(f"task {task!r} exceeded its {timeout:g}s timeout")
        self.task = task
        self.timeout = timeout
