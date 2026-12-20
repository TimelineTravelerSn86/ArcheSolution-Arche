"""Every contract of the pool module. Implementations depend on these, never on each other."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Iterable, Iterator
from typing import Any, Protocol, runtime_checkable

from arche.pool.handle import TaskHandle
from arche.pool.models import PoolStats, TaskEvent, TaskInfo


@runtime_checkable
class PoolSettings(Protocol):
    """The settings this module reserves.

    A settings module satisfies this by declaring fields with these names. At runtime a
    partial source is fine: missing keys fall back to the defaults in ``properties.PoolConfig``.
    """

    @property
    def pool_threads(self) -> int: ...

    @property
    def pool_async_concurrency(self) -> int: ...

    @property
    def pool_queue_size(self) -> int: ...

    @property
    def pool_overflow(self) -> str: ...

    @property
    def pool_task_timeout(self) -> float: ...

    @property
    def pool_retries(self) -> int: ...

    @property
    def pool_backoff(self) -> str: ...

    @property
    def pool_backoff_base(self) -> float: ...

    @property
    def pool_backoff_max(self) -> float: ...

    @property
    def pool_backoff_jitter(self) -> float: ...

    @property
    def pool_log_tasks(self) -> bool: ...

    @property
    def pool_slow_task_seconds(self) -> float: ...

    @property
    def pool_shutdown_timeout(self) -> float: ...

    @property
    def pool_history_size(self) -> int: ...

    @property
    def pool_history_path(self) -> str: ...

    @property
    def pool_history_max_rows(self) -> int: ...

    @property
    def pool_thread_name_prefix(self) -> str: ...

    @property
    def pool_loop(self) -> str: ...


@runtime_checkable
class LoopRunner(Protocol):
    """An event loop the async lane can use: its own thread, or a host's loop."""

    @property
    def loop(self) -> asyncio.AbstractEventLoop: ...

    @property
    def running(self) -> bool: ...

    def start(self) -> asyncio.AbstractEventLoop: ...

    def call_soon(self, callback: Callable[..., object], *args: object) -> None: ...

    def run(self, coroutine: Coroutine[Any, Any, Any]) -> Any: ...

    def stop(self, timeout: float | None = ...) -> None: ...


@runtime_checkable
class BackoffStrategy(Protocol):
    """Seconds to wait after the ``attempt``-th failed attempt (1 = the first)."""

    def delay(self, attempt: int) -> float: ...


@runtime_checkable
class PoolObserver(Protocol):
    """Hears about every task event. Called on whatever thread caused it: keep it quick.

    Each task's own events arrive in order (queued, started, retries, final). Events of
    *different* tasks may interleave or swap places when tasks end on different threads at
    nearly the same moment, so do not infer an overall order from arrival order: use the
    event's ``timestamp``. A task's handle completes just before its final event is delivered.
    """

    def on_event(self, event: TaskEvent) -> None: ...


@runtime_checkable
class StatsCodec(Protocol):
    """Pool stats and task records <-> bytes, for transports and files."""

    def dumps(self, value: PoolStats | TaskInfo) -> bytes: ...

    def loads(self, data: bytes) -> dict[str, Any]: ...


@runtime_checkable
class Submitter(Protocol):
    """Anything that can run work: the pool itself, or a view of it with preset options."""

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> TaskHandle[Any]: ...

    async def run(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any: ...

    def map(self, fn: Callable[..., Any], /, *iterables: Iterable[Any]) -> Iterator[Any]: ...

    async def amap(self, fn: Callable[..., Any], /, *iterables: Iterable[Any]) -> list[Any]: ...

    def with_options(self, **options: Any) -> Submitter: ...


@runtime_checkable
class PoolProtocol(Submitter, Protocol):
    """What other modules should depend on when they need to run work."""

    @property
    def closed(self) -> bool: ...

    def gather(
        self, handles: Iterable[TaskHandle[Any]], *, return_exceptions: bool = False
    ) -> list[Any]: ...

    def runs_on(self, loop: asyncio.AbstractEventLoop) -> bool: ...

    def stats(self) -> PoolStats: ...

    def history(self, limit: int | None = None) -> tuple[TaskInfo, ...]: ...

    def subscribe(self, observer: PoolObserver) -> Callable[[], None]: ...

    def shutdown(
        self, *, wait: bool = True, cancel_pending: bool = False, timeout: float | None = None
    ) -> None: ...
