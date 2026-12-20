"""The Pool service: run sync callables on worker threads and coroutines on a private event
loop, with one set of rules for both.

Rules shared by both lanes:

* each lane has a bounded wait queue (``pool_queue_size``); a full queue blocks the caller or
  raises ``PoolFullError`` (``pool_overflow``);
* a task that raises is retried up to ``pool_retries`` times with back-off, if the exception
  is one of its ``retry_on`` types;
* ``pool_task_timeout`` is a budget for the whole task, retries included. Coroutines are
  really cancelled. A worker thread cannot be interrupted, so its handle fails with
  ``TaskTimeoutError`` right away while the function runs on until it returns and its result
  is discarded (a timed-out task is never retried);
* every step is an event sent to observers; counting, logging and history are observers.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import dataclasses
import functools
import inspect
import itertools
import random
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from typing import Any, Self

from arche.core import DeferredLogger, LogTarget
from arche.pool.backoff import make_backoff
from arche.pool.errors import PoolClosedError, PoolError, PoolFullError, TaskTimeoutError
from arche.pool.handle import TaskHandle, _Task
from arche.pool.loopthread import HostLoop, LoopThread
from arche.pool.models import (
    FINAL_EVENTS,
    EventKind,
    Lane,
    PoolStats,
    TaskEvent,
    TaskInfo,
    TaskOptions,
)
from arche.pool.observers import LogObserver, RecentTasks, StatsCollector
from arche.pool.properties import PoolConfig
from arche.pool.protocols import LoopRunner, PoolObserver
from arche.pool.timers import Watchdog

_POLICY = "policy"  # follow pool_overflow: block or reject
_NOWAIT = "nowait"  # never block the caller: raise _WouldBlock instead


class _WouldBlock(Exception):
    """Internal: the queue is full and the caller must not block (it is on an event loop)."""


def is_async_callable(fn: object) -> bool:
    """True for coroutine functions, partials of them, and objects with an async ``__call__``."""
    target = fn
    while isinstance(target, functools.partial):
        target = target.func
    return inspect.iscoroutinefunction(target) or inspect.iscoroutinefunction(
        getattr(target, "__call__", None)  # noqa: B004
    )


def _name_of(fn: object) -> str:
    target = fn
    while isinstance(target, functools.partial):
        target = target.func
    return str(getattr(target, "__qualname__", None) or repr(target))


def _results(handles: list[TaskHandle[Any]]) -> Iterator[Any]:
    try:
        for handle in handles:
            yield handle.result()
    finally:
        for handle in handles:
            handle.cancel()  # no-op for finished tasks; stops the rest if the caller gave up


class _Submitting:
    """The calls shared by the pool and by views of it with preset options."""

    _options: TaskOptions

    def _enqueue(
        self,
        options: TaskOptions,
        fn: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        mode: str,
    ) -> TaskHandle[Any]:
        raise NotImplementedError

    def _root(self) -> Pool:
        raise NotImplementedError

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> TaskHandle[Any]:
        """Queue ``fn(*args, **kwargs)``. Coroutine functions go to the async lane, anything
        else to a worker thread. Do not call this from the pool's own coroutines when the queue
        may be full and ``pool_overflow`` is ``block``; use ``await pool.run(...)`` instead."""
        return self._enqueue(self._options, fn, args, kwargs, _POLICY)

    async def run(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        """Run ``fn`` and wait for it without blocking the calling event loop."""
        try:
            handle = self._enqueue(self._options, fn, args, kwargs, _NOWAIT)
        except _WouldBlock:  # queue full and we may wait: do it off the loop
            handle = await asyncio.to_thread(
                self._enqueue, self._options, fn, args, kwargs, _POLICY
            )
        return await handle

    def map(self, fn: Callable[..., Any], /, *iterables: Iterable[Any]) -> Iterator[Any]:
        """Like ``builtins.map``, run in the pool: results come back in input order."""
        handles = [self.submit(fn, *args) for args in zip(*iterables, strict=False)]
        return _results(handles)

    async def amap(self, fn: Callable[..., Any], /, *iterables: Iterable[Any]) -> list[Any]:
        """Async ``map``: all results, in input order."""
        calls = (self.run(fn, *args) for args in zip(*iterables, strict=False))
        return list(await asyncio.gather(*calls))

    def with_options(self, **changes: Any) -> PoolView:
        """A view that submits with these ``TaskOptions`` preset (``timeout=5``, ...)."""
        return PoolView(self._root(), dataclasses.replace(self._options, **changes))


class PoolView(_Submitting):
    """The same pool, with options preset. Cheap to create; owns nothing."""

    def __init__(self, pool: Pool, options: TaskOptions) -> None:
        self._pool = pool
        self._options = options

    def _enqueue(
        self,
        options: TaskOptions,
        fn: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        mode: str,
    ) -> TaskHandle[Any]:
        return self._pool._enqueue(options, fn, args, kwargs, mode)

    def _root(self) -> Pool:
        return self._pool


class Pool(_Submitting):
    """Implements ``PoolProtocol``.

    ``Pool(settings)`` takes anything with ``pool_*`` attributes, or ``None`` for defaults.
    Threads and the event loop start on first use, never in the constructor.
    """

    def __init__(
        self,
        settings: object | None = None,
        *,
        logger: LogTarget | None = None,
        observers: Iterable[PoolObserver] = (),
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._config = PoolConfig(settings)
        self._options = TaskOptions()
        self._clock, self._wall, self._rng = clock, wall, rng
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)

        self._lock = threading.RLock()  # guards the queue, counters and flags below
        self._work = threading.Condition(self._lock)  # idle workers wait here for tasks
        self._room = threading.Condition(self._lock)  # blocked submitters wait here for room
        self._lane_lock = threading.Lock()  # guards lazy creation of the loop and watchdog
        self._ids = itertools.count(1)
        self._closing = False
        self._abort = threading.Event()  # set when running work should be given up on
        self._closed = threading.Event()  # set when shutdown has finished
        self._queue: deque[_Task] = deque()
        self._workers: list[threading.Thread] = []
        self._idle = 0
        self._thread_limit = 0
        self._pending = {Lane.THREAD: 0, Lane.ASYNC: 0}
        self._busy = {Lane.THREAD: 0, Lane.ASYNC: 0}
        self._live: set[_Task] = set()

        self._loop: LoopRunner | None = None
        self._bound_loop: asyncio.AbstractEventLoop | None = None
        self._sem: asyncio.Semaphore | None = None
        self._atasks: set[asyncio.Task[Any]] = set()
        self._watchdog: Watchdog | None = None

        self._stats = StatsCollector()
        self._recent = RecentTasks(self._config.history_size)
        self._observer_lock = threading.Lock()
        # The counters are deliberately not in this list: _emit updates them last, so once
        # stats() shows a task as finished every observer has already seen that event.
        self._observers: tuple[PoolObserver, ...] = (
            self._recent,
            LogObserver(self._log, self._config),
            *observers,
        )

    # -- public ---------------------------------------------------------------------
    @property
    def closed(self) -> bool:
        """True once shutdown has begun: no new tasks are accepted."""
        return self._closing

    def gather(
        self, handles: Iterable[TaskHandle[Any]], *, return_exceptions: bool = False
    ) -> list[Any]:
        """Wait for ``handles`` and return their results in order."""
        results: list[Any] = []
        for handle in handles:
            try:
                results.append(handle.result())
            except Exception as exc:
                if not return_exceptions:
                    raise
                results.append(exc)
        return results

    def stats(self) -> PoolStats:
        """Counters and gauges. A task's handle completes a moment *before* its counter moves
        (observers hear about it in between), so read stats after ``shutdown()`` or after
        waiting on a counter if you need exact totals."""
        counters = self._stats.counters()
        with self._lock:
            return PoolStats(
                **counters,
                pending_threads=self._pending[Lane.THREAD],
                pending_async=self._pending[Lane.ASYNC],
                running_threads=self._busy[Lane.THREAD],
                running_async=self._busy[Lane.ASYNC],
                workers=len(self._workers),
                closed=self._closing,
            )

    def history(self, limit: int | None = None) -> tuple[TaskInfo, ...]:
        """Recently finished tasks (``pool_history_size`` of them), newest first by the order
        their final events arrived: tasks that end within microseconds of each other on
        different threads may appear swapped. ``info.finished_at`` is the exact time."""
        return self._recent.snapshot(limit)

    def subscribe(self, observer: PoolObserver) -> Callable[[], None]:
        """Send every task event to ``observer``. Returns the unsubscribe function."""
        with self._observer_lock:
            self._observers = (*self._observers, observer)

        def unsubscribe() -> None:
            with self._observer_lock:
                self._observers = tuple(o for o in self._observers if o is not observer)

        return unsubscribe

    def attach_logger(self, logger: LogTarget) -> None:
        """Start logging to ``logger``; anything held back so far is replayed first."""
        self._log.attach(logger)

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Run coroutines on ``loop`` (a host's, e.g. the web server's) instead of a private
        thread, so they can share its connections and clients. Only possible before the async
        lane starts, or again for the loop it already uses."""
        with self._lane_lock:
            if self._loop is not None:
                if self._loop.loop is loop:
                    return
                raise PoolError("the async lane already runs on a different event loop")
            self._bound_loop = loop

    def runs_on(self, loop: asyncio.AbstractEventLoop) -> bool:
        """True if coroutines submitted to this pool run on ``loop``."""
        with self._lane_lock:
            if self._loop is not None:
                return self._loop.loop is loop
            return self._bound_loop is loop and self._config.loop == "auto"

    async def ashutdown(
        self, *, wait: bool = True, cancel_pending: bool = False, timeout: float | None = None
    ) -> None:
        """``shutdown`` for coroutines: waits in a helper thread, so the loop stays free."""
        await asyncio.to_thread(
            functools.partial(
                self.shutdown, wait=wait, cancel_pending=cancel_pending, timeout=timeout
            )
        )

    def shutdown(
        self, *, wait: bool = True, cancel_pending: bool = False, timeout: float | None = None
    ) -> None:
        """Stop accepting tasks and finish up.

        Queued and running tasks are completed unless ``cancel_pending``. After ``timeout``
        seconds (default ``pool_shutdown_timeout``; 0 = no limit) whatever is left is
        cancelled, and worker threads still inside a function are abandoned. With
        ``wait=False`` this returns at once and finishes in the background.
        """
        if wait:
            self._refuse_on_lane_loop()
        with self._lock:
            first = not self._closing
            self._closing = True
            self._work.notify_all()
            self._room.notify_all()
        if not first:
            if wait:
                self._closed.wait(timeout)
            return
        limit = self._config.shutdown_timeout if timeout is None else timeout
        deadline = None if limit <= 0 else self._clock() + limit
        if wait:
            self._finish_shutdown(cancel_pending, deadline)
        else:
            threading.Thread(
                target=self._finish_shutdown,
                args=(cancel_pending, deadline),
                name=f"{self._config.thread_name_prefix}-shutdown",
                daemon=True,
            ).start()

    def _refuse_on_lane_loop(self) -> None:
        """Waiting for coroutines from the very loop that runs them would deadlock."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            return
        runner = self._loop
        if runner is not None and runner.loop is running:
            raise PoolError(
                "shutdown() would block the event loop the pool runs on; "
                "use 'await pool.ashutdown()' (or wait=False) there"
            )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.shutdown()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await asyncio.to_thread(self.shutdown)

    def __repr__(self) -> str:
        state = "closed" if self._closing else "open"
        pending, busy = sum(self._pending.values()), sum(self._busy.values())
        return f"<Pool {state} pending={pending} busy={busy}>"

    # -- submitting -----------------------------------------------------------------
    def _root(self) -> Pool:
        return self

    def _enqueue(
        self,
        options: TaskOptions,
        fn: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        mode: str,
    ) -> TaskHandle[Any]:
        if not callable(fn):
            raise TypeError(f"{fn!r} is not callable")
        config = self._config
        coroutine_fn = is_async_callable(fn)
        lane = options.lane or (Lane.ASYNC if coroutine_fn else Lane.THREAD)
        if lane is Lane.THREAD and coroutine_fn:
            raise TypeError("a coroutine function cannot run on the thread lane")
        task = _Task(
            next(self._ids),
            fn,
            args,
            kwargs,
            name=options.name or _name_of(fn),
            lane=lane,
            timeout=config.task_timeout if options.timeout is None else options.timeout,
            retries=config.retries if options.retries is None else options.retries,
            retry_on=options.retry_on or (Exception,),
            backoff=options.backoff
            or make_backoff(
                config.backoff,
                config.backoff_base,
                config.backoff_max,
                config.backoff_jitter,
                self._rng,
            ),
            submitted_at=self._wall(),
        )
        task.future.add_done_callback(functools.partial(self._on_done, task))
        if lane is Lane.ASYNC:
            self._ensure_async_lane()
        with self._lock:
            self._admit(task, mode)
            self._pending[lane] += 1
            self._live.add(task)
            self._emit(EventKind.QUEUED, task)
            if lane is Lane.THREAD:
                self._queue.append(task)
                self._spawn_worker_locked()
                self._work.notify()
            else:
                assert self._loop is not None
                self._loop.call_soon(self._spawn_async, task)  # while locked: see shutdown
        return TaskHandle(task)

    def _admit(self, task: _Task, mode: str) -> None:
        """Wait (or refuse) until the task's lane has room. Caller holds ``_lock``."""
        config = self._config
        while True:
            if self._closing:
                raise PoolClosedError("the pool is shut down and takes no new tasks")
            limit = config.queue_size
            if limit == 0 or self._pending[task.lane] < limit:
                return
            if config.overflow == "reject":
                self._emit(EventKind.REJECTED, task)
                raise PoolFullError(str(task.lane), limit)
            if mode == _NOWAIT:
                raise _WouldBlock
            self._room.wait()  # woken whenever a queued task starts or is cancelled

    # -- events ---------------------------------------------------------------------
    def _emit(
        self,
        kind: EventKind,
        task: _Task,
        *,
        duration: float | None = None,
        delay: float | None = None,
        error: BaseException | None = None,
    ) -> None:
        event = TaskEvent(
            kind,
            task.id,
            task.name,
            task.lane,
            task.attempts,
            self._wall(),
            duration,
            delay,
            error,
            task.info() if kind in FINAL_EVENTS else None,
        )
        for observer in (*self._observers, self._stats):
            try:
                observer.on_event(event)
            except Exception as exc:  # an observer must never break the pool
                self._log.error(
                    "pool observer failed", observer=type(observer).__name__, error=repr(exc)
                )

    def _elapsed(self, task: _Task) -> float:
        return self._clock() - task.started_mono

    # -- bookkeeping shared by both lanes ---------------------------------------------
    def _release_slot(self, task: _Task) -> None:
        with self._lock:
            if task.slot_held:
                task.slot_held = False
                self._pending[task.lane] -= 1
                self._room.notify_all()

    def _begin(self, task: _Task) -> None:
        with self._lock:
            if task.slot_held:
                task.slot_held = False
                self._pending[task.lane] -= 1
            self._busy[task.lane] += 1
            # last, so a task never reports RUNNING while it still counts as pending
            task.started_mono = self._clock()
            task.started_at = self._wall()
            self._room.notify_all()
        self._emit(EventKind.STARTED, task)

    def _end(self, task: _Task) -> None:
        with self._lock:
            self._busy[task.lane] -= 1

    def _settle(
        self, task: _Task, *, value: Any = None, error: BaseException | None = None
    ) -> bool:
        """Record the outcome. The first one wins; later ones (a result arriving after a
        timeout or cancellation) are discarded and this returns False."""
        if task.finished_at is None:
            task.finished_at = self._wall()
        try:
            if error is None:
                task.future.set_result(value)
            else:
                task.future.set_exception(error)
        except concurrent.futures.InvalidStateError:
            return False
        return True

    def _succeed(self, task: _Task, value: Any) -> None:
        if self._settle(task, value=value):
            self._emit(EventKind.SUCCEEDED, task, duration=self._elapsed(task))
        else:
            self._log.debug("abandoned task finished late", task=task.name, task_id=task.id)

    def _fail(self, task: _Task, error: BaseException) -> None:
        if self._settle(task, error=error):
            self._emit(EventKind.FAILED, task, duration=self._elapsed(task), error=error)
        else:
            self._log.debug("abandoned task failed late", task=task.name, task_id=task.id)

    def _expire(self, task: _Task) -> None:
        error = TaskTimeoutError(task.name, task.timeout)
        if self._settle(task, error=error):
            self._emit(EventKind.TIMEOUT, task, duration=self._elapsed(task), error=error)

    def _retry_delay(self, task: _Task) -> float | None:
        """Seconds to wait before the next attempt, or None when attempts are used up."""
        if task.attempts > task.retries:
            return None
        return max(0.0, task.backoff.delay(task.attempts))

    def _on_done(self, task: _Task, future: concurrent.futures.Future[Any]) -> None:
        with self._lock:
            self._live.discard(task)
        if not future.cancelled():
            return
        if task.finished_at is None:
            task.finished_at = self._wall()
        self._release_slot(task)
        atask, loop = task.atask, self._loop
        if atask is not None and loop is not None:
            with contextlib.suppress(RuntimeError):  # the loop may already be closed
                loop.call_soon(atask.cancel)
        self._emit(EventKind.CANCELLED, task)

    # -- thread lane ------------------------------------------------------------------
    def _spawn_worker_locked(self) -> None:
        if self._thread_limit == 0:
            self._thread_limit = self._config.threads
        if len(self._queue) > self._idle and len(self._workers) < self._thread_limit:
            worker = threading.Thread(
                target=self._worker_loop,
                name=f"{self._config.thread_name_prefix}-{len(self._workers) + 1}",
                daemon=True,
            )
            self._workers.append(worker)
            worker.start()

    def _worker_loop(self) -> None:
        while True:
            with self._lock:
                while not self._queue:
                    if self._closing:
                        return
                    self._idle += 1
                    self._work.wait()
                    self._idle -= 1
                task = self._queue.popleft()
            if not task.future.set_running_or_notify_cancel():
                continue  # cancelled while queued; _on_done already did the bookkeeping
            self._begin(task)
            self._run_in_thread(task)

    def _run_in_thread(self, task: _Task) -> None:
        cancel_timer: Callable[[], None] | None = None
        if task.timeout > 0:
            with contextlib.suppress(RuntimeError):  # watchdog closed: shutting down
                cancel_timer = self._get_watchdog().schedule(
                    task.timeout, functools.partial(self._expire, task)
                )
        try:
            self._attempt_in_thread(task)
        finally:
            if cancel_timer is not None:
                cancel_timer()
            self._end(task)

    def _attempt_in_thread(self, task: _Task) -> None:
        while True:
            task.attempts += 1
            try:
                value = task.fn(*task.args, **task.kwargs)
            except task.retry_on as exc:
                delay = None if task.future.done() else self._retry_delay(task)
                if delay is None:
                    self._fail(task, exc)
                    return
                self._emit(EventKind.RETRY, task, delay=delay, error=exc)
                if self._abort.wait(delay):  # shutdown gave up on us
                    self._fail(task, exc)
                    return
            except BaseException as exc:
                self._fail(task, exc)
                return
            else:
                self._succeed(task, value)
                return

    def _get_watchdog(self) -> Watchdog:
        with self._lane_lock:
            if self._watchdog is None:
                name = f"{self._config.thread_name_prefix}-watchdog"
                self._watchdog = Watchdog(self._clock, name)
            return self._watchdog

    # -- async lane -------------------------------------------------------------------
    def _ensure_async_lane(self) -> None:
        with self._lane_lock:
            if self._loop is not None:
                return
            if self._closing:
                raise PoolClosedError("the pool is shut down and takes no new tasks")
            runner: LoopRunner
            if self._bound_loop is not None and self._config.loop == "auto":
                runner = HostLoop(self._bound_loop)
            else:
                runner = LoopThread(f"{self._config.thread_name_prefix}-loop")
            runner.start()
            self._sem = asyncio.Semaphore(self._config.async_concurrency)
            self._loop = runner

    def _spawn_async(self, task: _Task) -> None:  # runs on the loop thread
        atask = asyncio.get_running_loop().create_task(self._run_async(task))
        task.atask = atask
        self._atasks.add(atask)
        atask.add_done_callback(self._atasks.discard)

    async def _run_async(self, task: _Task) -> None:
        assert self._sem is not None
        async with self._sem:  # waiting here is what "pending" means for this lane
            if task.future.done():
                return  # cancelled while it waited
            self._begin(task)
            try:
                value = await self._execute_async(task)
            except asyncio.CancelledError:
                task.future.cancel()  # a no-op if the handle was cancelled first
                raise
            except TaskTimeoutError:
                self._expire(task)
            except BaseException as exc:
                self._fail(task, exc)
            else:
                self._succeed(task, value)
            finally:
                self._end(task)

    async def _execute_async(self, task: _Task) -> Any:
        if task.timeout <= 0:
            return await self._attempt_async(task)
        deadline = asyncio.timeout(task.timeout)
        try:
            async with deadline:
                return await self._attempt_async(task)
        except TimeoutError:
            if deadline.expired():
                raise TaskTimeoutError(task.name, task.timeout) from None
            raise  # the task itself raised TimeoutError: an ordinary failure

    async def _attempt_async(self, task: _Task) -> Any:
        while True:
            task.attempts += 1
            try:
                return await task.fn(*task.args, **task.kwargs)
            except asyncio.CancelledError:
                raise
            except task.retry_on as exc:
                delay = self._retry_delay(task)
                if delay is None:
                    raise
                self._emit(EventKind.RETRY, task, delay=delay, error=exc)
                await asyncio.sleep(delay)

    async def _wait_async(self, timeout: float | None) -> int:
        """Wait for async tasks to end; returns how many are still running."""
        pending = {atask for atask in self._atasks if not atask.done()}
        if not pending:
            return 0
        _done, still = await asyncio.wait(pending, timeout=timeout)
        return len(still)

    # -- shutdown ---------------------------------------------------------------------
    def _remaining(self, deadline: float | None) -> float | None:
        return None if deadline is None else max(0.0, deadline - self._clock())

    def _give_up(self) -> None:
        """Cancel everything cancellable and end back-off waits."""
        self._abort.set()
        for task in list(self._live):
            task.future.cancel()

    def _finish_shutdown(self, cancel_pending: bool, deadline: float | None) -> None:
        self._log.info("pool shutting down", **self._gauges())
        if cancel_pending:
            self._give_up()
        with self._lane_lock:
            loop = self._loop
        with self._lock:
            workers = list(self._workers)

        for worker in workers:
            worker.join(self._remaining(deadline))
        running_coroutines = 0
        if loop is not None and loop.running:
            with contextlib.suppress(Exception):
                running_coroutines = loop.run(self._wait_async(self._remaining(deadline))).result()

        stuck = sum(worker.is_alive() for worker in workers)
        if (stuck or running_coroutines) and not self._abort.is_set():
            self._give_up()  # the deadline passed: stop waiting
            for worker in workers:
                worker.join(0.5)
            if loop is not None and loop.running:
                with contextlib.suppress(Exception):
                    loop.run(self._wait_async(1.0)).result()
            stuck = sum(worker.is_alive() for worker in workers)
        if stuck:
            self._log.warning("abandoned worker threads still inside a task", workers=stuck)

        if loop is not None:
            loop.stop()
        if self._watchdog is not None:
            self._watchdog.close()
        self._closed.set()
        self._log.info("pool stopped", **self._stats.counters())

    def _gauges(self) -> dict[str, int]:
        with self._lock:
            return {
                "pending": sum(self._pending.values()),
                "running": sum(self._busy.values()),
                "workers": len(self._workers),
            }
