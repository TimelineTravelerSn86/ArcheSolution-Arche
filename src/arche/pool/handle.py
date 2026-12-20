"""What ``submit`` returns, and the internal task record behind it."""

from __future__ import annotations

import asyncio
import concurrent.futures
from collections.abc import Callable, Generator
from typing import TYPE_CHECKING, Any

from arche.pool.errors import TaskTimeoutError
from arche.pool.models import Lane, TaskInfo, TaskState

if TYPE_CHECKING:
    from arche.pool.protocols import BackoffStrategy


class _Task:
    """Everything the pool knows about one task. Not part of the public surface."""

    __slots__ = (
        "args",
        "atask",
        "attempts",
        "backoff",
        "finished_at",
        "fn",
        "future",
        "id",
        "kwargs",
        "lane",
        "name",
        "retries",
        "retry_on",
        "slot_held",
        "started_at",
        "started_mono",
        "submitted_at",
        "timeout",
    )

    def __init__(
        self,
        task_id: int,
        fn: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        name: str,
        lane: Lane,
        timeout: float,
        retries: int,
        retry_on: tuple[type[BaseException], ...],
        backoff: BackoffStrategy,
        submitted_at: float,
    ) -> None:
        self.id = task_id
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.name = name
        self.lane = lane
        self.timeout = timeout
        self.retries = retries
        self.retry_on = retry_on
        self.backoff = backoff
        self.submitted_at = submitted_at
        self.future: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self.attempts = 0
        self.started_at: float | None = None
        self.started_mono = 0.0
        self.finished_at: float | None = None
        self.slot_held = True  # counted in the lane's pending total until it starts or is cancelled
        self.atask: asyncio.Task[Any] | None = None

    @property
    def state(self) -> TaskState:
        future = self.future
        if future.cancelled():
            return TaskState.CANCELLED
        if future.done():
            error = future.exception()
            if error is None:
                return TaskState.SUCCEEDED
            return TaskState.TIMED_OUT if isinstance(error, TaskTimeoutError) else TaskState.FAILED
        return TaskState.RUNNING if self.started_at is not None else TaskState.PENDING

    def info(self) -> TaskInfo:
        future = self.future
        error = None
        if future.done() and not future.cancelled():
            raised = future.exception()
            error = None if raised is None else repr(raised)
        return TaskInfo(
            self.id,
            self.name,
            self.lane,
            self.state,
            self.attempts,
            self.submitted_at,
            self.started_at,
            self.finished_at,
            error,
        )


class TaskHandle[T]:
    """A running or finished task. Block on it from threads, ``await`` it from coroutines.

    Cancelling works while a task is waiting in a queue and, for coroutines, while it runs.
    A task already running on a worker thread cannot be interrupted: ``cancel()`` returns False.
    """

    __slots__ = ("_task",)

    def __init__(self, task: _Task) -> None:
        self._task = task

    @property
    def id(self) -> int:
        return self._task.id

    @property
    def name(self) -> str:
        return self._task.name

    @property
    def lane(self) -> Lane:
        return self._task.lane

    @property
    def state(self) -> TaskState:
        return self._task.state

    def info(self) -> TaskInfo:
        return self._task.info()

    def done(self) -> bool:
        return self._task.future.done()

    def cancelled(self) -> bool:
        return self._task.future.cancelled()

    def running(self) -> bool:
        return self.state is TaskState.RUNNING

    def result(self, timeout: float | None = None) -> T:
        """The return value; raises what the task raised, ``CancelledError`` or ``TimeoutError``."""
        return self._task.future.result(timeout)  # type: ignore[no-any-return]

    def exception(self, timeout: float | None = None) -> BaseException | None:
        return self._task.future.exception(timeout)

    def cancel(self) -> bool:
        return self._task.future.cancel()

    def add_done_callback(self, callback: Callable[[TaskHandle[T]], None]) -> None:
        """Call ``callback(handle)`` when the task ends, on the thread that ended it."""
        self._task.future.add_done_callback(lambda _future: callback(self))

    def __await__(self) -> Generator[Any, None, T]:
        return asyncio.wrap_future(self._task.future).__await__()

    def __repr__(self) -> str:
        return f"<TaskHandle #{self.id} {self.name} {self.state}>"
