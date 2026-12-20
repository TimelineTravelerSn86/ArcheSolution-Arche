import time
from types import SimpleNamespace

import pytest

from arche.core import Handle
from arche.logging import LogApi, LoggerProtocol, MemorySink
from arche.pool import (
    EventKind,
    Pool,
    PoolApi,
    PoolConfig,
    PoolProtocol,
    PoolSettings,
    TaskState,
)
from arche.pool.adapters.sqlite_history import SqliteHistory
from arche.settings import EnvSource, SettingsApi

FAST = {"pool_backoff": "fixed", "pool_backoff_base": 0.001, "pool_backoff_jitter": 0.0}


def wait_until(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.002)
    raise AssertionError("condition not reached in time")


def finished(pool):
    """Tasks whose final event has been fully delivered (counters move after every observer)."""
    stats = pool.stats()
    return stats.succeeded + stats.failed + stats.cancelled + stats.timed_out


def boot(environ):
    """The wiring from the docs: settings <-> logging first, then the pool joins both."""
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    log_api = LogApi()
    log_api.connect(settings_api.provided())
    memory = MemorySink()  # attached before settings connects, so replayed messages are captured
    log_api.logger().add_sink(memory)
    settings_api.connect(log_api.provided())
    pool_api = PoolApi()
    pool_api.connect({**settings_api.provided(), **log_api.provided()})
    return settings_api, log_api, pool_api, memory


# -- the port ---------------------------------------------------------------------------
def test_spec_declares_what_is_provided_and_optional():
    spec = PoolApi.spec
    assert spec.provides == (PoolProtocol,) and spec.requires == ()
    assert set(spec.optional) == {PoolSettings, LoggerProtocol}
    assert PoolApi().missing({}) == ()  # everything it receives is optional


def test_handles_identify_the_pool_contract():
    (handle,) = PoolApi().handles()
    assert handle.module == "arche.pool" and handle.protocol == "PoolProtocol"
    assert Handle.from_token(handle.to_token()).accepts(PoolProtocol)


def test_provided_gives_the_pool_without_starting_anything():
    api = PoolApi()
    try:
        pool = api.provided()[PoolProtocol]
        assert isinstance(pool, PoolProtocol) and pool is api.pool
        assert pool.stats().workers == 0 and pool._loop is None
    finally:
        api.close()


def test_settings_connected_after_the_pool_exists_apply_to_the_same_pool():
    api = PoolApi()
    pool = api.pool
    calls = []

    def always():
        calls.append(1)
        raise ValueError

    try:
        with pytest.raises(ValueError):
            pool.submit(always).result(5)
        assert len(calls) == 1  # module defaults: no retries

        api.connect({PoolSettings: SimpleNamespace(pool_retries=2, **FAST)})
        calls.clear()
        with pytest.raises(ValueError):
            pool.submit(always).result(5)
        assert len(calls) == 3 and api.pool is pool  # same pool, new behavior
    finally:
        api.close()


def test_constructor_settings_and_partial_sources_work():
    api = PoolApi(SimpleNamespace(pool_threads=2))
    try:
        assert PoolConfig(api._switch).threads == 2 and PoolConfig(api._switch).retries == 0
    finally:
        api.close()


def test_a_logger_connected_later_receives_what_was_held_back_under_the_pool_name():
    log_api = LogApi()
    memory = MemorySink()
    log_api.logger().add_sink(memory)
    api = PoolApi()
    pool = api.pool
    try:
        with pytest.raises(ZeroDivisionError):
            pool.submit(lambda: 1 / 0).result(5)
        wait_until(lambda: pool.stats().failed == 1)
        api.connect(log_api.provided())
        record = next(r for r in memory.records if r.message == "task failed")
        assert record.logger == "arche.pool" and record.fields["deferred"] is True
    finally:
        api.close()
        log_api.close()


def test_close_shuts_the_pool_down_and_a_new_one_is_built_on_demand():
    api = PoolApi()
    first = api.pool
    first.submit(lambda: 1).result(5)
    api.close()
    assert first.closed
    second = api.pool
    try:
        assert second is not first and second.submit(lambda: 2).result(5) == 2
    finally:
        api.close()


# -- three modules together -------------------------------------------------------------
def test_pool_is_configured_by_settings_and_follows_runtime_changes():
    settings_api, log_api, pool_api, _memory = boot(
        {
            "ARCHE_LOG_CONSOLE": "false",
            "ARCHE_POOL_RETRIES": "1",
            "ARCHE_POOL_BACKOFF": "fixed",
            "ARCHE_POOL_BACKOFF_BASE": "0.001",
            "ARCHE_POOL_BACKOFF_JITTER": "0",
        }
    )
    pool, settings = pool_api.pool, settings_api.settings
    calls = []

    def always():
        calls.append(1)
        raise ValueError

    try:
        with pytest.raises(ValueError):
            pool.submit(always).result(5)
        assert len(calls) == 2  # ARCHE_POOL_RETRIES=1 from the environment layer

        settings.set("pool_retries", 3)
        calls.clear()
        with pytest.raises(ValueError):
            pool.submit(always).result(5)
        assert len(calls) == 4  # live: same pool, no rebuild

        settings.reset("pool_retries")
        assert settings.explain("pool_retries").layer == "env"
    finally:
        pool_api.close()
        log_api.close()


def test_pool_logs_through_logging_and_the_debug_switch_is_a_setting():
    settings_api, log_api, pool_api, memory = boot(
        {"ARCHE_LOG_CONSOLE": "false", "ARCHE_LOG_LEVEL": "debug"}
    )
    pool, settings = pool_api.pool, settings_api.settings
    try:
        pool.submit(lambda: 1).result(5)
        wait_until(lambda: pool.stats().succeeded == 1)
        assert not [r for r in memory.records if r.logger == "arche.pool"]  # quiet by default

        settings.set("pool_log_tasks", True)
        pool.with_options(name="job").submit(lambda: 2).result(5)
        wait_until(lambda: pool.stats().succeeded == 2)
        lines = [(r.message, r.fields["task"]) for r in memory.records if r.logger == "arche.pool"]
        assert lines == [("task queued", "job"), ("task started", "job"), ("task succeeded", "job")]
    finally:
        pool_api.close()
        log_api.close()


def test_reserved_pool_keys_are_known_to_settings_with_their_types():
    settings_api, log_api, pool_api, _memory = boot({"ARCHE_LOG_CONSOLE": "false"})
    try:
        specs = settings_api.settings.specs()
        keys = {spec.key: spec for spec in specs if spec.key.startswith("pool_")}
        assert len(keys) == 18 and keys["pool_threads"].annotation is int
        assert keys["pool_task_timeout"].annotation is float
        assert keys["pool_log_tasks"].annotation is bool
        assert settings_api.settings.explain("pool_overflow").doc.startswith("When a queue is full")
        with pytest.raises(ValueError, match="pool_threads"):
            settings_api.settings.set("pool_threads", 0)  # the pool's own cast guards the value
    finally:
        pool_api.close()
        log_api.close()


def test_known_pool_keys_pass_and_misspelled_ones_are_still_reported():
    settings_api, log_api, pool_api, memory = boot(
        {"ARCHE_LOG_CONSOLE": "false", "ARCHE_POOL_THREADS": "3", "ARCHE_POOL_TYPO": "1"}
    )
    try:
        assert settings_api.settings.get("pool_threads") == 3
        warnings = [r for r in memory.records if r.message == "unknown settings ignored"]
        assert warnings and warnings[0].fields["keys"] == ["pool_typo"]
    finally:
        pool_api.close()
        log_api.close()


# -- sqlite history ---------------------------------------------------------------------
def test_sqlite_history_records_final_events_only_and_is_queryable():
    store = SqliteHistory(":memory:")
    with Pool(observers=[store]) as pool:
        pool.with_options(name="ok").submit(lambda: 1).result(5)
        wait_until(lambda: finished(pool) == 1)  # a handle completes just before its event arrives

        def bad():
            raise ValueError("no")

        with pytest.raises(ValueError):
            pool.with_options(name="bad").submit(bad).result(5)
        wait_until(lambda: finished(pool) == 2)
    rows = store.query()
    assert [(r["name"], r["state"], r["attempts"]) for r in rows] == [
        ("bad", "failed", 1),
        ("ok", "succeeded", 1),
    ]
    assert "ValueError" in rows[0]["error"] and rows[1]["error"] is None
    assert rows[1]["duration"] >= 0
    assert [r["name"] for r in store.query(state=TaskState.FAILED)] == ["bad"]
    assert len(store.query(limit=1)) == 1
    store.close()


def test_sqlite_history_ignores_non_final_events_and_bounds_its_size():
    from arche.pool import Lane, TaskEvent

    store = SqliteHistory(":memory:", max_rows=3)
    store.on_event(TaskEvent(EventKind.STARTED, 1, "x", Lane.THREAD, 1, 0.0))
    assert store.query() == []
    with Pool(observers=[store]) as pool:
        for number in range(8):
            pool.with_options(name=f"t{number}").submit(lambda: None).result(5)
            # Wait for each task's event before starting the next: events of tasks that end
            # on different threads at nearly the same moment can arrive out of order.
            wait_until(lambda n=number: finished(pool) == n + 1)
    assert [r["name"] for r in store.query()] == ["t7", "t6", "t5"]


def test_the_api_records_history_when_a_path_is_configured(tmp_path):
    db = tmp_path / "state" / "pool.sqlite3"
    api = PoolApi(SimpleNamespace(pool_history_path=str(db), pool_history_max_rows=100))
    pool = api.pool
    pool.with_options(name="job").submit(lambda: 1).result(5)
    wait_until(lambda: pool.stats().succeeded == 1)
    api.close()
    store = SqliteHistory(db)
    assert [r["name"] for r in store.query()] == ["job"]
    store.close()
