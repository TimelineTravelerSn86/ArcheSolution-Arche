"""The module's reserved settings, declared as descriptors.

Same contract as ``LoggingConfig``: nothing here requires a settings module to exist.
``PoolConfig(None)`` yields the defaults; ``PoolConfig(any_object)`` reads matching ``pool_*``
attributes live and falls back to the defaults for missing ones.

Most keys are read every time they matter (per task, per event). The ones marked "read when"
are read once, because threads and event loops cannot be resized while running.
"""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import (
    non_negative_float,
    non_negative_int,
    one_of,
    positive_int,
    to_bool,
    unit_float,
)


class PoolConfig(SettingsView):
    threads = SettingRef(
        "pool_threads", 4, positive_int, "Worker threads for sync tasks (read when first needed)."
    )
    async_concurrency = SettingRef(
        "pool_async_concurrency",
        64,
        positive_int,
        "Coroutines running at once (read when the async lane starts).",
    )
    queue_size = SettingRef(
        "pool_queue_size", 1000, non_negative_int, "Tasks allowed to wait per lane (0 = no limit)."
    )
    overflow = SettingRef(
        "pool_overflow",
        "block",
        one_of("block", "reject"),
        'When a queue is full: "block" the caller or "reject" with PoolFullError.',
    )
    task_timeout = SettingRef(
        "pool_task_timeout",
        0.0,
        non_negative_float,
        "Seconds a task may run, retries included (0 = no limit).",
    )
    retries = SettingRef(
        "pool_retries", 0, non_negative_int, "Extra attempts after a task raises (0 = none)."
    )
    backoff = SettingRef(
        "pool_backoff",
        "exponential",
        one_of("exponential", "fixed"),
        'Delay between attempts: "exponential" or "fixed".',
    )
    backoff_base = SettingRef(
        "pool_backoff_base", 0.1, non_negative_float, "First retry delay in seconds."
    )
    backoff_max = SettingRef(
        "pool_backoff_max", 30.0, non_negative_float, "Longest retry delay in seconds."
    )
    backoff_jitter = SettingRef(
        "pool_backoff_jitter", 0.1, unit_float, "Random spread of retry delays (0 to 1)."
    )
    log_tasks = SettingRef(
        "pool_log_tasks", False, to_bool, "Log every task's life cycle at debug level."
    )
    slow_task_seconds = SettingRef(
        "pool_slow_task_seconds",
        0.0,
        non_negative_float,
        "Warn about tasks slower than this many seconds (0 = off).",
    )
    shutdown_timeout = SettingRef(
        "pool_shutdown_timeout",
        30.0,
        non_negative_float,
        "Seconds shutdown() waits before abandoning running tasks (0 = forever).",
    )
    history_size = SettingRef(
        "pool_history_size",
        100,
        non_negative_int,
        "Finished tasks kept in memory (read when the pool is created; 0 = none).",
    )
    history_path = SettingRef(
        "pool_history_path",
        "",
        str,
        "sqlite file recording finished tasks (read when the pool is created; empty = off).",
    )
    history_max_rows = SettingRef(
        "pool_history_max_rows",
        10_000,
        non_negative_int,
        "Rows kept in the sqlite history (0 = no limit).",
    )
    thread_name_prefix = SettingRef(
        "pool_thread_name_prefix", "arche-pool", str, "Prefix of worker thread names."
    )
    loop = SettingRef(
        "pool_loop",
        "auto",
        one_of("auto", "own"),
        'Where coroutines run: "auto" shares the host\'s event loop when an engine starts the '
        'pool inside one, "own" always uses a private loop thread (read when the lane starts).',
    )
