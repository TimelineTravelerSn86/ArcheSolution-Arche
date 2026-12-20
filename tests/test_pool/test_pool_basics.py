import functools
import json
import threading
import time
from types import SimpleNamespace

import pytest

from arche.core import protocol_members
from arche.core.casts import non_negative_float, non_negative_int, one_of, positive_int, unit_float
from arche.pool import (
    ExponentialBackoff,
    FixedBackoff,
    JsonStatsCodec,
    Lane,
    PoolConfig,
    PoolSettings,
    PoolStats,
    TaskInfo,
    TaskOptions,
    TaskState,
    is_async_callable,
    make_backoff,
)
from arche.pool.timers import Watchdog


def wait_until(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.002)
    raise AssertionError("condition not reached in time")


# -- reserved settings ------------------------------------------------------------------
def test_config_defaults_without_any_settings():
    cfg = PoolConfig(None)
    assert (cfg.threads, cfg.async_concurrency) == (4, 64)
    assert (cfg.queue_size, cfg.overflow) == (1000, "block")
    assert (cfg.task_timeout, cfg.retries) == (0.0, 0)
    assert (cfg.backoff, cfg.log_tasks) == ("exponential", False)
    assert cfg.history_path == "" and cfg.thread_name_prefix == "arche-pool"


def test_config_reads_partial_sources_live_and_coerces():
    source = SimpleNamespace(pool_threads="8", pool_overflow=" REJECT ", pool_log_tasks="yes")
    cfg = PoolConfig(source)
    assert (cfg.threads, cfg.overflow, cfg.log_tasks, cfg.retries) == (8, "reject", True, 0)
    source.pool_threads = 2
    assert cfg.threads == 2


def test_config_keys_and_the_protocol_cannot_drift_apart():
    reserved = {ref.key for ref in PoolConfig.specs()}
    assert reserved == set(protocol_members(PoolSettings))
    assert len(reserved) == 18 and all(key.startswith("pool_") for key in reserved)


def test_every_reserved_key_has_a_doc_and_a_default_the_cast_accepts():
    for ref in PoolConfig.specs():
        assert ref.doc, ref.key
        assert ref.cast is None or ref.cast(ref.default) == ref.default


def test_casts_reject_bad_values_with_value_error():
    for bad in ("0", 0, "x"):
        with pytest.raises(ValueError):
            positive_int(bad)
    with pytest.raises(ValueError, match="negative"):
        non_negative_int(-1)
    with pytest.raises(ValueError):
        non_negative_float(float("nan"))
    with pytest.raises(ValueError):
        non_negative_float(-0.1)
    for bad in (1.5, -0.1, float("nan")):
        with pytest.raises(ValueError, match="between"):
            unit_float(bad)
    pick = one_of("block", "reject")
    assert pick(" Block ") == "block"
    with pytest.raises(ValueError, match="block, reject"):
        pick("drop")


# -- backoff ------------------------------------------------------------------------------
def test_exponential_backoff_doubles_and_caps():
    backoff = ExponentialBackoff(0.1, 1.0)
    assert [backoff.delay(n) for n in (1, 2, 3, 4, 5, 6)] == [0.1, 0.2, 0.4, 0.8, 1.0, 1.0]
    assert backoff.delay(5000) == 1.0  # float overflow is handled, not raised


def test_jitter_spreads_within_the_given_fraction():
    low = ExponentialBackoff(1.0, 10.0, jitter=0.25, rng=lambda: 0.0)
    mid = ExponentialBackoff(1.0, 10.0, jitter=0.25, rng=lambda: 0.5)
    high = ExponentialBackoff(1.0, 10.0, jitter=0.25, rng=lambda: 1.0)
    assert (low.delay(1), mid.delay(1), high.delay(1)) == (0.75, 1.0, 1.25)
    assert FixedBackoff(2.0, jitter=1.0, rng=lambda: 0.0).delay(3) == 0.0  # never negative


def test_make_backoff_picks_the_strategy_by_name():
    assert isinstance(make_backoff("fixed", 0.5, 9.0, 0.0), FixedBackoff)
    assert make_backoff("fixed", 0.5, 9.0, 0.0).delay(7) == 0.5
    assert isinstance(make_backoff("exponential", 0.5, 9.0, 0.0), ExponentialBackoff)


# -- watchdog -----------------------------------------------------------------------------
def test_watchdog_fires_in_deadline_order_and_cancel_works():
    dog = Watchdog()
    fired = []
    try:
        dog.schedule(0.06, lambda: fired.append("late"))
        dog.schedule(0.02, lambda: fired.append("early"))
        cancel = dog.schedule(0.04, lambda: fired.append("cancelled"))
        cancel()
        assert dog.pending == 2
        wait_until(lambda: len(fired) == 2)
        assert fired == ["early", "late"]
    finally:
        dog.close()


def test_watchdog_survives_a_failing_callback_and_refuses_work_when_closed():
    dog = Watchdog()
    done = threading.Event()
    dog.schedule(0.0, lambda: 1 / 0)
    dog.schedule(0.01, done.set)
    assert done.wait(2)
    dog.close()
    with pytest.raises(RuntimeError, match="closed"):
        dog.schedule(1, lambda: None)


# -- models -------------------------------------------------------------------------------
def test_task_options_validate():
    assert TaskOptions().timeout is None
    with pytest.raises(ValueError, match="timeout"):
        TaskOptions(timeout=-1)
    with pytest.raises(ValueError, match="retries"):
        TaskOptions(retries=-1)


def test_stats_totals_and_json_round_trip():
    stats = PoolStats(5, 4, 3, 1, 0, 0, 2, 0, 1, 2, 3, 4, 3, False)
    assert (stats.pending, stats.running) == (3, 7)
    codec = JsonStatsCodec()
    assert codec.loads(codec.dumps(stats))["pending_async"] == 2
    with pytest.raises(ValueError, match="object"):
        codec.loads(b"[1]")


def test_task_info_duration_and_dict():
    info = TaskInfo(1, "f", Lane.THREAD, TaskState.SUCCEEDED, 1, 10.0, 11.0, 13.5, None)
    assert info.duration == 2.5
    assert info.to_dict()["state"] == "succeeded" and info.to_dict()["lane"] == "thread"
    assert json.loads(JsonStatsCodec().dumps(info))["name"] == "f"
    pending = TaskInfo(1, "f", Lane.ASYNC, TaskState.PENDING, 0, 1.0, None, None, None)
    assert pending.duration is None


# -- lane detection -----------------------------------------------------------------------
async def _co(x):
    return x


class _AsyncCallable:
    async def __call__(self, x):
        return x


class _Plain:
    def method(self):
        return 1


def test_is_async_callable_recognises_every_shape_of_coroutine_function():
    assert is_async_callable(_co)
    assert is_async_callable(functools.partial(functools.partial(_co, 1)))
    assert is_async_callable(_AsyncCallable())
    assert not is_async_callable(lambda: 1)
    assert not is_async_callable(len)
    assert not is_async_callable(_Plain().method)
    assert not is_async_callable(functools.partial(len))
