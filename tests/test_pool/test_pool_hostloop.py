import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from arche.core import Status
from arche.pool import Pool, PoolApi, PoolError
from arche.pool.loopthread import HostLoop, LoopThread


def run(coro):
    return asyncio.run(coro)


async def where():
    return threading.get_ident()


# -- the loop runners -------------------------------------------------------------------
def test_a_host_loop_runs_coroutines_on_the_loop_that_owns_it_and_is_never_stopped():
    async def main():
        runner = HostLoop(asyncio.get_running_loop())
        assert runner.start() is asyncio.get_running_loop() and runner.running
        future = await asyncio.to_thread(lambda: runner.run(where()).result(5))
        assert future == threading.get_ident()  # ran on this very thread: the host's loop
        runner.stop()
        assert runner.running  # stop() left the loop alone

    run(main())


def test_the_two_runners_share_one_shape():
    thread = LoopThread("t")
    try:
        loop = thread.start()
        assert thread.loop is loop and thread.running
        assert thread.run(where()).result(5) != threading.get_ident()
    finally:
        thread.stop()
    assert not thread.running


# -- binding the pool to a host loop --------------------------------------------------------
def test_coroutines_run_on_the_hosts_thread_once_the_pool_is_bound_to_its_loop():
    async def main():
        pool = Pool(SimpleNamespace())
        loop = asyncio.get_running_loop()
        pool.bind_loop(loop)
        assert pool.runs_on(loop)
        assert await pool.run(where) == threading.get_ident()  # same thread as the caller
        assert (
            pool.submit(lambda: threading.get_ident()).result(5) != threading.get_ident()
        )  # threads unaffected
        await pool.ashutdown()
        return pool

    pool = run(main())
    assert pool.closed


def test_by_default_coroutines_run_on_a_private_loop_thread():
    async def main():
        pool = Pool()
        try:
            assert not pool.runs_on(asyncio.get_running_loop())
            return await pool.run(where)
        finally:
            await pool.ashutdown()

    assert run(main()) != threading.get_ident()


def test_runs_on_is_false_for_other_loops_and_true_after_the_lane_starts():
    async def main():
        pool = Pool()
        loop = asyncio.get_running_loop()
        other = asyncio.new_event_loop()
        try:
            pool.bind_loop(loop)
            assert pool.runs_on(loop) and not pool.runs_on(other)
            await pool.run(where)  # starts the lane
            assert pool.runs_on(loop) and not pool.runs_on(other)
        finally:
            other.close()
            await pool.ashutdown()

    run(main())


def test_the_loop_cannot_be_changed_once_the_lane_runs_elsewhere():
    pool = Pool()
    try:
        pool.submit(where).result(5)  # starts the private loop thread

        async def main():
            with pytest.raises(PoolError, match="already runs on a different"):
                pool.bind_loop(asyncio.get_running_loop())

        run(main())
    finally:
        pool.shutdown()


def test_binding_the_same_loop_again_is_fine():
    async def main():
        pool = Pool()
        loop = asyncio.get_running_loop()
        pool.bind_loop(loop)
        await pool.run(where)
        pool.bind_loop(loop)  # already on it
        await pool.ashutdown()

    run(main())


def test_pool_loop_own_ignores_the_binding():
    async def main():
        pool = Pool(SimpleNamespace(pool_loop="own"))
        loop = asyncio.get_running_loop()
        pool.bind_loop(loop)
        try:
            assert not pool.runs_on(loop)
            return await pool.run(where)
        finally:
            await pool.ashutdown()

    assert run(main()) != threading.get_ident()


# -- shutting down without deadlocking the host ---------------------------------------------
def test_blocking_shutdown_on_the_loop_the_pool_runs_on_is_refused_instead_of_deadlocking():
    async def main():
        pool = Pool()
        pool.bind_loop(asyncio.get_running_loop())
        await pool.run(where)
        with pytest.raises(PoolError, match="ashutdown"):
            pool.shutdown()
        pool.shutdown(wait=False)  # allowed: it does not wait
        await asyncio.sleep(0.05)

    run(main())


def test_ashutdown_waits_for_running_coroutines_without_freezing_the_loop():
    async def main():
        pool = Pool()
        pool.bind_loop(asyncio.get_running_loop())

        async def work():
            await asyncio.sleep(0.1)
            return "done"

        handle = pool.submit(work)
        ticks = 0

        async def heartbeat():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        beat = asyncio.ensure_future(heartbeat())
        await pool.ashutdown()
        beat.cancel()
        assert handle.result(0) == "done" and ticks >= 5  # the loop kept turning while we waited

    run(main())


def test_shutting_down_after_the_host_loop_has_gone_does_not_hang():
    holder = {}

    async def main():
        pool = Pool()
        pool.bind_loop(asyncio.get_running_loop())
        await pool.run(where)
        holder["pool"] = pool

    run(main())  # the loop is closed when asyncio.run returns
    started = time.monotonic()
    holder["pool"].shutdown(timeout=2)
    assert time.monotonic() - started < 3


# -- PoolApi under an engine ----------------------------------------------------------------
def test_pool_api_start_shares_the_running_loop_and_stop_shuts_down_off_the_loop():
    async def main():
        api = PoolApi()
        await api.start()
        loop = asyncio.get_running_loop()
        assert api.pool.runs_on(loop)
        assert await api.pool.run(where) == threading.get_ident()
        health = api.health()
        await api.stop()
        return health, api.health()

    running, stopped = run(main())
    assert running.status is Status.OK and "running" in running.detail
    assert stopped.status is Status.DOWN


def test_pool_api_start_respects_pool_loop_own():
    async def main():
        api = PoolApi(SimpleNamespace(pool_loop="own"))
        await api.start()
        try:
            return api.pool.runs_on(asyncio.get_running_loop())
        finally:
            await api.stop()

    assert run(main()) is False


def test_pool_api_start_keeps_a_lane_that_already_runs_elsewhere():
    async def main():
        api = PoolApi()
        api.pool.submit(where).result(5)  # lane started on its own thread before the engine began
        await api.start()  # must not raise
        try:
            return api.pool.runs_on(asyncio.get_running_loop())
        finally:
            await api.stop()

    assert run(main()) is False
