import asyncio
import concurrent.futures
import contextlib
import threading
import time
from types import SimpleNamespace

import pytest

from arche.pool import (
    EventKind,
    FixedBackoff,
    Lane,
    Pool,
    PoolClosedError,
    PoolFullError,
    PoolProtocol,
    TaskOptions,
    TaskState,
    TaskTimeoutError,
)

FAST = {"pool_backoff": "fixed", "pool_backoff_base": 0.001, "pool_backoff_jitter": 0.0}


def wait_until(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.002)
    raise AssertionError("condition not reached in time")


def make_pool(**settings):
    return Pool(SimpleNamespace(**settings))


@contextlib.contextmanager
def gated(**settings):
    """A pool plus a gate. The gate is opened before shutdown so a failing test cannot hang."""
    gate = threading.Event()
    pool = make_pool(**settings)
    try:
        yield pool, gate
    finally:
        gate.set()
        pool.shutdown(timeout=5)


def finished(pool):
    """Tasks whose final event has been fully delivered (counters move after every observer)."""
    stats = pool.stats()
    return stats.succeeded + stats.failed + stats.cancelled + stats.timed_out


class FakeLog:
    def __init__(self):
        self.records = []

    def _add(self, level, message, fields):
        self.records.append((level, message, fields))

    def debug(self, message, *args, exc_info=None, **fields):
        self._add("debug", message, {**fields, "exc_info": exc_info})

    def info(self, message, *args, exc_info=None, **fields):
        self._add("info", message, {**fields, "exc_info": exc_info})

    def warning(self, message, *args, exc_info=None, **fields):
        self._add("warning", message, {**fields, "exc_info": exc_info})

    def error(self, message, *args, exc_info=None, **fields):
        self._add("error", message, {**fields, "exc_info": exc_info})

    def messages(self, level=None):
        return [m for lv, m, _ in self.records if level is None or lv == level]

    def fields(self, message):
        return next(f for _, m, f in self.records if m == message)


class Recorder:
    def __init__(self):
        self.events = []

    def on_event(self, event):
        self.events.append(event)

    def kinds(self):
        return [e.kind for e in self.events]


def block(gate):
    gate.wait(5)
    return "released"


async def ablock(gate):
    while not gate.is_set():
        await asyncio.sleep(0.003)
    return "released"


# -- running work -----------------------------------------------------------------------
def test_a_sync_callable_runs_on_a_named_worker_thread_and_returns_its_value():
    with make_pool(pool_thread_name_prefix="unit") as pool:
        handle = pool.submit(lambda a, b=0: (a + b, threading.current_thread().name), 1, b=2)
        value, thread_name = handle.result(5)
        assert value == 3 and thread_name == "unit-1"
        assert handle.state is TaskState.SUCCEEDED and handle.lane is Lane.THREAD
        assert handle.info().attempts == 1 and handle.info().duration is not None


def test_a_coroutine_function_runs_on_the_pools_own_loop_not_the_callers_thread():
    async def where():
        return threading.current_thread().name

    with make_pool(pool_thread_name_prefix="unit") as pool:
        handle = pool.submit(where)
        assert handle.lane is Lane.ASYNC and handle.result(5) == "unit-loop"


def test_exceptions_surface_on_the_handle_not_in_the_pool():
    def boom():
        raise KeyError("nope")

    with make_pool() as pool:
        handle = pool.submit(boom)
        with pytest.raises(KeyError):
            handle.result(5)
        assert isinstance(handle.exception(5), KeyError)
        assert handle.state is TaskState.FAILED and "KeyError" in handle.info().error
        assert pool.submit(lambda: 1).result(5) == 1  # the worker survived


def test_bad_submissions_are_refused_up_front():
    async def co():
        return 1

    with make_pool() as pool:
        with pytest.raises(TypeError, match="callable"):
            pool.submit(42)
        with pytest.raises(TypeError, match="thread lane"):
            pool.with_options(lane=Lane.THREAD).submit(co)
        assert pool.stats().submitted == 0


def test_a_sync_function_returning_a_coroutine_can_be_forced_onto_the_async_lane():
    async def co(x):
        return x * 2

    with make_pool() as pool:
        view = pool.with_options(lane=Lane.ASYNC)
        assert view.submit(lambda: co(21)).result(5) == 42


def test_nothing_starts_until_work_is_submitted_and_idle_workers_are_reused():
    with make_pool(pool_threads=4) as pool:
        assert pool.stats().workers == 0
        for number in range(5):
            assert pool.submit(lambda n=number: n).result(5) == number
        assert pool.stats().workers == 1
        assert pool._loop is None  # the event loop is only started for coroutines


def test_thread_concurrency_never_exceeds_the_limit_and_does_reach_it():
    lock, state = threading.Lock(), {"now": 0, "peak": 0}
    release = threading.Event()

    def work():
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        release.wait(5)
        with lock:
            state["now"] -= 1

    with gated(pool_threads=3) as (pool, gate):
        handles = [pool.submit(work) for _ in range(9)]
        wait_until(lambda: state["now"] == 3)
        assert pool.stats().running_threads == 3 and pool.stats().pending_threads == 6
        release.set()
        pool.gather(handles)
        assert state["peak"] == 3 and pool.stats().workers == 3


def test_async_concurrency_is_bounded_by_the_semaphore():
    state = {"now": 0, "peak": 0}

    async def work():
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        await asyncio.sleep(0.01)
        state["now"] -= 1

    with make_pool(pool_async_concurrency=3) as pool:
        pool.gather([pool.submit(work) for _ in range(12)])
        assert state["peak"] == 3 and pool.stats().succeeded == 12


# -- queue limits -----------------------------------------------------------------------
def test_reject_policy_raises_when_the_queue_is_full_and_counts_it():
    with gated(pool_threads=1, pool_queue_size=2, pool_overflow="reject") as (pool, gate):
        running = pool.submit(block, gate)
        wait_until(lambda: running.running())
        queued = [pool.submit(block, gate) for _ in range(2)]
        with pytest.raises(PoolFullError, match="thread queue is full") as info:
            pool.submit(block, gate)
        assert info.value.limit == 2 and info.value.lane == "thread"
        assert pool.stats().rejected == 1 and pool.stats().pending_threads == 2
        gate.set()
        assert pool.gather([running, *queued]) == ["released"] * 3
        assert pool.submit(lambda: "again").result(5) == "again"  # room again


def test_block_policy_makes_the_submitter_wait_for_room():
    with gated(pool_threads=1, pool_queue_size=1, pool_overflow="block") as (pool, gate):
        running = pool.submit(block, gate)
        wait_until(lambda: running.running())
        pool.submit(block, gate)  # fills the queue
        outcome = {}

        def submit_third():
            outcome["handle"] = pool.submit(lambda: "third")

        thread = threading.Thread(target=submit_third)
        thread.start()
        thread.join(0.15)
        assert thread.is_alive()  # still waiting for a free slot
        gate.set()
        thread.join(5)
        assert not thread.is_alive() and outcome["handle"].result(5) == "third"


def test_run_waits_for_room_without_freezing_the_callers_event_loop():
    async def main():
        with gated(pool_threads=1, pool_queue_size=1) as (pool, gate):
            running = pool.submit(block, gate)
            wait_until(lambda: running.running())
            pool.submit(block, gate)  # queue is now full
            waiting = asyncio.ensure_future(pool.run(lambda: "ran"))
            ticks = 0
            for _ in range(10):  # the loop keeps turning while run() waits for room
                await asyncio.sleep(0.01)
                ticks += 1
            assert ticks == 10 and not waiting.done()
            gate.set()
            assert await asyncio.wait_for(waiting, 5) == "ran"

    asyncio.run(main())


def test_each_lane_has_its_own_queue_limit():
    limits = {"pool_threads": 1, "pool_async_concurrency": 1, "pool_queue_size": 1}
    with gated(pool_overflow="reject", **limits) as (pool, gate):
        busy = pool.submit(block, gate)
        wait_until(busy.running)
        pool.submit(block, gate)  # thread lane: running + 1 queued
        with pytest.raises(PoolFullError):
            pool.submit(block, gate)
        first = pool.submit(ablock, gate)
        wait_until(lambda: first.running())
        pool.submit(ablock, gate)  # async lane still has room
        with pytest.raises(PoolFullError, match="async"):
            pool.submit(ablock, gate)


def test_a_queue_size_of_zero_means_no_limit():
    with gated(pool_threads=1, pool_queue_size=0, pool_overflow="reject") as (pool, gate):
        handles = [pool.submit(block, gate) for _ in range(50)]
        assert pool.stats().rejected == 0
        gate.set()
        pool.gather(handles)


# -- cancellation -----------------------------------------------------------------------
def test_a_queued_thread_task_can_be_cancelled_and_never_runs():
    ran = []
    with gated(pool_threads=1) as (pool, gate):
        first = pool.submit(block, gate)
        wait_until(lambda: first.running())
        second = pool.submit(lambda: ran.append("second"))
        assert pool.stats().pending_threads == 1
        assert second.cancel() and second.cancelled() and second.state is TaskState.CANCELLED
        assert pool.stats().pending_threads == 0 and pool.stats().cancelled == 1
        with pytest.raises(concurrent.futures.CancelledError):
            second.result(1)
        gate.set()
        first.result(5)
        pool.shutdown()
        assert ran == []


def test_a_running_thread_task_cannot_be_cancelled():
    with gated(pool_threads=1) as (pool, gate):
        handle = pool.submit(block, gate)
        wait_until(lambda: handle.running())
        assert handle.cancel() is False
        gate.set()
        assert handle.result(5) == "released"


def test_a_running_coroutine_can_be_cancelled_and_sees_the_cancellation():
    cleaned = threading.Event()

    async def forever():
        try:
            await asyncio.sleep(60)
        finally:
            cleaned.set()

    with make_pool() as pool:
        handle = pool.submit(forever)
        wait_until(lambda: handle.running())
        assert handle.cancel()
        with pytest.raises(concurrent.futures.CancelledError):
            handle.result(2)
        assert cleaned.wait(2)
        wait_until(lambda: pool.stats().running_async == 0)
        assert pool.stats().cancelled == 1


def test_a_coroutine_waiting_for_a_slot_can_be_cancelled_and_never_starts():
    started = []

    async def mark():
        started.append(1)

    with gated(pool_async_concurrency=1) as (pool, gate):
        first = pool.submit(ablock, gate)
        wait_until(lambda: first.running())
        second = pool.submit(mark)
        wait_until(lambda: pool.stats().pending_async == 1)
        assert second.cancel()
        wait_until(lambda: pool.stats().pending_async == 0)
        gate.set()
        first.result(5)
        pool.shutdown()
        assert started == []


def test_awaiting_a_handle_and_cancelling_the_awaiter_cancels_the_task():
    async def main(pool):
        async def slow():
            await asyncio.sleep(60)

        handle = pool.submit(slow)
        wait_until(lambda: handle.running())
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(handle, 0.05)
        wait_until(handle.cancelled)

    with make_pool() as pool:
        asyncio.run(main(pool))


# -- retries ----------------------------------------------------------------------------
def test_a_sync_task_is_retried_until_it_succeeds():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ValueError("not yet")
        return "ok"

    recorder = Recorder()
    with Pool(SimpleNamespace(**FAST), observers=[recorder]) as pool:
        handle = pool.with_options(retries=2).submit(flaky)
        assert handle.result(5) == "ok" and handle.info().attempts == 3
        assert pool.stats().retried == 2 and pool.stats().succeeded == 1
    assert recorder.kinds() == [
        EventKind.QUEUED,
        EventKind.STARTED,
        EventKind.RETRY,
        EventKind.RETRY,
        EventKind.SUCCEEDED,
    ]
    assert recorder.events[2].delay == 0.001 and isinstance(recorder.events[2].error, ValueError)


def test_retries_run_out_and_the_last_error_wins():
    def always():
        raise ValueError("again")

    with Pool(SimpleNamespace(**FAST)) as pool:
        handle = pool.with_options(retries=3).submit(always)
        with pytest.raises(ValueError, match="again"):
            handle.result(5)
        assert handle.info().attempts == 4
        assert pool.stats().failed == 1 and pool.stats().retried == 3


def test_only_the_listed_exception_types_are_retried():
    calls = []

    def wrong_kind():
        calls.append(1)
        raise KeyError("not retryable")

    with Pool(SimpleNamespace(**FAST)) as pool:
        handle = pool.with_options(retries=5, retry_on=(ValueError,)).submit(wrong_kind)
        with pytest.raises(KeyError):
            handle.result(5)
        assert len(calls) == 1


def test_coroutines_retry_too_and_use_the_default_from_settings():
    calls = []

    async def flaky():
        calls.append(1)
        if len(calls) < 2:
            raise ValueError("once")
        return "done"

    with Pool(SimpleNamespace(pool_retries=1, **FAST)) as pool:
        assert pool.submit(flaky).result(5) == "done" and pool.stats().retried == 1


def test_retries_are_read_from_settings_at_submit_time():
    settings = SimpleNamespace(pool_retries=0, **FAST)
    calls = []

    def always():
        calls.append(1)
        raise ValueError

    with Pool(settings) as pool:
        with pytest.raises(ValueError):
            pool.submit(always).result(5)
        settings.pool_retries = 2
        calls.clear()
        with pytest.raises(ValueError):
            pool.submit(always).result(5)
        assert len(calls) == 3


def test_a_custom_backoff_strategy_decides_the_delays():
    recorder = Recorder()

    def always():
        raise ValueError

    with Pool(observers=[recorder]) as pool:
        handle = pool.with_options(retries=2, backoff=FixedBackoff(0.002)).submit(always)
        with pytest.raises(ValueError):
            handle.result(5)
    assert [e.delay for e in recorder.events if e.kind is EventKind.RETRY] == [0.002, 0.002]


# -- timeouts ---------------------------------------------------------------------------
def test_a_coroutine_that_overruns_is_really_cancelled():
    cleaned = threading.Event()

    async def slow():
        try:
            await asyncio.sleep(60)
        finally:
            cleaned.set()

    with make_pool() as pool:
        handle = pool.with_options(timeout=0.05).submit(slow)
        with pytest.raises(TaskTimeoutError, match="0.05s") as info:
            handle.result(5)
        assert isinstance(info.value, TimeoutError) and handle.state is TaskState.TIMED_OUT
        assert cleaned.wait(2)
        wait_until(lambda: pool.stats().running_async == 0)
        assert pool.stats().timed_out == 1 and pool.stats().failed == 0


def test_a_timeout_error_raised_by_the_task_itself_is_an_ordinary_failure():
    async def raises_timeout():
        raise TimeoutError("from inside")

    with make_pool(pool_task_timeout=5.0) as pool:
        handle = pool.submit(raises_timeout)
        with pytest.raises(TimeoutError, match="from inside"):
            handle.result(5)
        assert handle.state is TaskState.FAILED and pool.stats().timed_out == 0


def test_a_thread_task_times_out_softly_and_is_never_retried():
    started, finished, calls = threading.Event(), threading.Event(), []
    gate = threading.Event()

    def stuck():
        calls.append(1)
        started.set()
        gate.wait(5)
        finished.set()
        return "late"

    pool = Pool(SimpleNamespace(pool_threads=1, pool_retries=3, **FAST))
    try:
        handle = pool.with_options(timeout=0.05).submit(stuck)
        assert started.wait(2)
        with pytest.raises(TaskTimeoutError):
            handle.result(2)
        assert handle.state is TaskState.TIMED_OUT
        assert pool.stats().running_threads == 1  # the function is still inside its thread
        gate.set()
        assert finished.wait(2)
        wait_until(lambda: pool.stats().running_threads == 0)
        assert handle.state is TaskState.TIMED_OUT  # the late result was discarded
        assert len(calls) == 1 and pool.stats().timed_out == 1 and pool.stats().succeeded == 0
    finally:
        gate.set()
        pool.shutdown(timeout=5)


def test_the_timeout_budget_covers_retries_and_back_off():
    calls = []

    async def always():
        calls.append(1)
        raise ValueError

    settings = SimpleNamespace(
        pool_backoff="fixed", pool_backoff_base=0.04, pool_backoff_jitter=0.0
    )
    with Pool(settings) as pool:
        handle = pool.with_options(timeout=0.15, retries=1000).submit(always)
        with pytest.raises(TaskTimeoutError):
            handle.result(5)
        assert 2 <= len(calls) < 10


def test_zero_timeout_means_none_and_options_override_settings():
    async def napper():
        await asyncio.sleep(0.05)
        return "slept"

    with make_pool(pool_task_timeout=0.01) as pool:
        with pytest.raises(TaskTimeoutError):
            pool.submit(napper).result(5)
        assert pool.with_options(timeout=0).submit(napper).result(5) == "slept"


# -- mapping, gathering, views ----------------------------------------------------------
def test_map_and_amap_keep_input_order_and_stop_at_the_shortest_input():
    with make_pool() as pool:
        assert list(pool.map(lambda x, y: x * y, [1, 2, 3], [10, 10, 10, 10])) == [10, 20, 30]

        async def double(x):
            await asyncio.sleep(0.01 * (4 - x))  # finish in reverse order
            return x * 2

        assert asyncio.run(pool.amap(double, [1, 2, 3])) == [2, 4, 6]


def test_map_raises_the_first_failure_and_cancels_what_is_still_queued():
    ran = []

    def work(x):
        if x == 0:
            raise ValueError("first")
        ran.append(x)
        time.sleep(0.01)

    with make_pool(pool_threads=1) as pool:
        results = pool.map(work, range(50))
        with pytest.raises(ValueError, match="first"):
            list(results)
        pool.shutdown()
        assert len(ran) < 49  # the rest of the queue was cancelled


def test_gather_can_return_exceptions_instead_of_raising():
    def maybe(x):
        if x == 1:
            raise KeyError(x)
        return x

    with make_pool() as pool:
        handles = [pool.submit(maybe, x) for x in range(3)]
        mixed = pool.gather(handles, return_exceptions=True)
        assert mixed[0] == 0 and isinstance(mixed[1], KeyError) and mixed[2] == 2
        with pytest.raises(KeyError):
            pool.gather(handles)


def test_run_awaits_a_result_and_handles_can_be_gathered_by_asyncio():
    async def main(pool):
        assert await pool.run(lambda x: x + 1, 1) == 2
        handles = [pool.submit(lambda n=n: n * n) for n in range(4)]
        return await asyncio.gather(*handles)

    with make_pool() as pool:
        assert asyncio.run(main(pool)) == [0, 1, 4, 9]


def test_views_preset_options_and_chain_without_touching_the_pool():
    recorder = Recorder()
    with Pool(observers=[recorder]) as pool:
        view = pool.with_options(name="job", retries=1).with_options(timeout=3)
        assert view._options == TaskOptions(name="job", retries=1, timeout=3)
        assert pool._options == TaskOptions()
        assert view.submit(lambda: 1).result(5) == 1
        assert recorder.events[0].name == "job"
        with pytest.raises(TypeError):
            pool.with_options(nonsense=1)
        with pytest.raises(ValueError):
            pool.with_options(retries=-1)
        assert isinstance(pool, PoolProtocol)


# -- observers, history, logging --------------------------------------------------------
def test_observers_see_the_whole_life_cycle_and_can_unsubscribe():
    first, second = Recorder(), Recorder()
    with Pool() as pool:
        pool.subscribe(first)
        stop = pool.subscribe(second)
        pool.submit(lambda: 1).result(5)
        wait_until(lambda: finished(pool) == 1)  # its SUCCEEDED event is delivered after result()
        stop()
        pool.submit(lambda: 2).result(5)
        wait_until(lambda: finished(pool) == 2)
    assert first.kinds() == [EventKind.QUEUED, EventKind.STARTED, EventKind.SUCCEEDED] * 2
    assert len(second.events) == 3 and first.events[2].info.state is TaskState.SUCCEEDED


def test_counters_move_only_after_every_observer_has_seen_the_event():
    seen = []

    class Peek:
        def __init__(self, pool_ref):
            self.pool_ref = pool_ref

        def on_event(self, event):
            if event.kind is EventKind.SUCCEEDED:
                seen.append(self.pool_ref[0].stats().succeeded)

    ref = []
    pool = Pool(observers=[Peek(ref)])
    ref.append(pool)
    try:
        pool.submit(lambda: 1).result(5)
        wait_until(lambda: pool.stats().succeeded == 1)
        assert seen == [0]  # the observer ran before the counter moved
        assert len(pool.history()) == 1  # ...and so did the history, ahead of the counter
    finally:
        pool.shutdown()


def test_each_tasks_own_events_stay_in_order_even_when_many_run_at_once():
    recorder = Recorder()
    with Pool(SimpleNamespace(pool_threads=4), observers=[recorder]) as pool:
        handles = [pool.submit(lambda n=n: n) for n in range(60)]
        pool.gather(handles)
        wait_until(lambda: finished(pool) == 60)
    per_task = {}
    for event in recorder.events:  # arrival order across tasks is NOT guaranteed...
        per_task.setdefault(event.task_id, []).append(event.kind)
    assert len(per_task) == 60  # ...but every single task saw its life cycle in order
    assert all(
        kinds == [EventKind.QUEUED, EventKind.STARTED, EventKind.SUCCEEDED]
        for kinds in per_task.values()
    )


def test_a_failing_observer_cannot_break_the_pool_and_is_reported():
    class Broken:
        def on_event(self, event):
            raise RuntimeError("observer bug")

    log = FakeLog()
    with Pool(observers=[Broken()], logger=log) as pool:
        assert pool.submit(lambda: "fine").result(5) == "fine"
    assert "pool observer failed" in log.messages("error")
    assert log.fields("pool observer failed")["observer"] == "Broken"


def test_history_keeps_the_newest_finished_tasks_up_to_the_configured_size():
    with make_pool(pool_history_size=3) as pool:
        for number in range(5):
            pool.with_options(name=f"t{number}").submit(lambda: None).result(5)
            wait_until(lambda n=number: finished(pool) == n + 1)
        assert [info.name for info in pool.history()] == ["t4", "t3", "t2"]
        assert len(pool.history(limit=1)) == 1
    with make_pool(pool_history_size=0) as pool:
        pool.submit(lambda: None).result(5)
        assert pool.history() == ()


def test_failures_and_retries_are_logged_at_warning_with_the_exception():
    log = FakeLog()

    def boom():
        raise ValueError("kaput")

    with Pool(SimpleNamespace(**FAST), logger=log) as pool:
        with pytest.raises(ValueError):
            pool.with_options(name="job", retries=1).submit(boom).result(5)
        wait_until(lambda: "task failed" in log.messages())
    retry, failed = log.fields("task will retry"), log.fields("task failed")
    assert retry["task"] == "job" and retry["attempt"] == 1 and "kaput" in retry["error"]
    assert isinstance(failed["exc_info"], ValueError) and failed["attempts"] == 2
    assert log.messages("debug") == []  # life-cycle lines are opt-in


def test_life_cycle_logging_follows_the_setting_live_and_slow_tasks_are_flagged():
    settings = SimpleNamespace(pool_log_tasks=False, pool_slow_task_seconds=0.02)
    log = FakeLog()
    with Pool(settings, logger=log) as pool:
        pool.submit(lambda: None).result(5)
        wait_until(lambda: pool.stats().succeeded == 1)
        assert log.messages("debug") == []
        settings.pool_log_tasks = True
        pool.submit(lambda: time.sleep(0.05)).result(5)
        wait_until(lambda: pool.stats().succeeded == 2)
    assert log.messages("debug") == ["task queued", "task started", "task succeeded"]
    assert log.fields("slow task")["limit"] == 0.02


def test_messages_before_a_logger_is_attached_are_replayed_in_order():
    log = FakeLog()
    pool = Pool()
    try:

        def boom():
            raise ValueError("x")

        with pytest.raises(ValueError):
            pool.submit(boom).result(5)
        wait_until(lambda: pool.stats().failed == 1)
        pool.attach_logger(log)
        assert log.messages() == ["task failed"]
        assert log.fields("task failed")["deferred"] is True
    finally:
        pool.shutdown()


# -- shutdown ---------------------------------------------------------------------------
def test_shutdown_finishes_queued_work_then_refuses_more():
    done = []
    pool = make_pool(pool_threads=1)
    handles = [pool.submit(lambda n=n: (time.sleep(0.01), done.append(n))) for n in range(5)]
    pool.shutdown()
    assert done == [0, 1, 2, 3, 4] and all(h.done() for h in handles)
    assert pool.closed and pool.stats().closed
    with pytest.raises(PoolClosedError):
        pool.submit(lambda: 1)

    async def co():
        return 1

    with pytest.raises(PoolClosedError):
        pool.submit(co)
    pool.shutdown()  # idempotent


def test_shutdown_waits_for_running_coroutines_and_stops_the_loop():
    async def work():
        await asyncio.sleep(0.05)
        return "finished"

    pool = make_pool()
    handle = pool.submit(work)
    wait_until(lambda: handle.running())
    pool.shutdown()
    assert handle.result(0) == "finished"
    assert not pool._loop.running


def test_shutdown_with_cancel_pending_drops_queued_and_running_coroutines_but_not_threads():
    ran = []
    gate = threading.Event()
    pool = make_pool(pool_threads=1)
    try:
        running = pool.submit(block, gate)
        wait_until(lambda: running.running())
        queued = pool.submit(lambda: ran.append(1))
        sleeper = pool.submit(ablock, threading.Event())
        wait_until(lambda: sleeper.running())
        threading.Timer(0.1, gate.set).start()
        pool.shutdown(cancel_pending=True)
        assert queued.cancelled() and sleeper.cancelled() and ran == []
        assert running.result(0) == "released"  # a running thread task is allowed to finish
    finally:
        gate.set()


def test_shutdown_gives_up_on_a_stuck_thread_after_the_timeout():
    gate = threading.Event()
    log = FakeLog()
    pool = Pool(SimpleNamespace(pool_threads=1), logger=log)
    try:
        handle = pool.submit(block, gate)
        wait_until(lambda: handle.running())
        started = time.monotonic()
        pool.shutdown(timeout=0.1)
        assert time.monotonic() - started < 3
        assert "abandoned worker threads still inside a task" in log.messages("warning")
        assert pool._closed.is_set()
    finally:
        gate.set()


def test_shutdown_during_a_retry_back_off_gives_up_at_once_when_cancelling():
    settings = SimpleNamespace(
        pool_backoff="fixed", pool_backoff_base=30.0, pool_backoff_jitter=0.0
    )
    pool = Pool(settings)
    handle = pool.with_options(retries=5).submit(lambda: 1 / 0)
    wait_until(lambda: pool.stats().retried == 1)
    started = time.monotonic()
    pool.shutdown(cancel_pending=True)
    assert time.monotonic() - started < 3
    with pytest.raises(ZeroDivisionError):
        handle.result(1)


def test_shutdown_without_waiting_returns_at_once_and_finishes_in_the_background():
    gate = threading.Event()
    pool = make_pool(pool_threads=1)
    try:
        handle = pool.submit(block, gate)
        wait_until(lambda: handle.running())
        started = time.monotonic()
        pool.shutdown(wait=False)
        assert time.monotonic() - started < 0.5 and pool.closed and not pool._closed.is_set()
        gate.set()
        wait_until(pool._closed.is_set)
    finally:
        gate.set()


def test_context_managers_shut_the_pool_down_sync_and_async():
    async def main():
        async with make_pool() as pool:
            assert await pool.run(lambda: 5) == 5
        return pool

    assert asyncio.run(main()).closed
    with make_pool() as pool:
        pass
    assert pool.closed


# -- hammering it -----------------------------------------------------------------------
def test_many_submitters_mixing_both_lanes_all_get_their_results_and_counters_add_up():
    async def square_async(x):
        await asyncio.sleep(0)
        return x * x

    def square(x):
        return x * x

    results, errors = [], []
    lock = threading.Lock()
    with make_pool(pool_threads=4, pool_async_concurrency=16, pool_queue_size=50) as pool:

        def submitter(base):
            try:
                handles = [
                    pool.submit(square if n % 2 else square_async, base * 100 + n)
                    for n in range(25)
                ]
                values = pool.gather(handles)
                with lock:
                    results.extend(values)
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=submitter, args=(b,)) for b in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert not errors and len(results) == 200
        assert sorted(results) == sorted((b * 100 + n) ** 2 for b in range(8) for n in range(25))
        wait_until(lambda: pool.stats().succeeded == 200)
        stats = pool.stats()
        assert (stats.submitted, stats.started, stats.failed) == (200, 200, 0)
        assert stats.pending == 0 and stats.running == 0 and stats.workers <= 4
