"""arche.pool: one pool for sync and async work, with queues, retries, timeouts and stats.

This file is only the module's public surface; everything is implemented elsewhere.
The sqlite history is not imported here: ``from arche.pool.adapters.sqlite_history import ...``
"""

from arche.pool._meta import NAME, VERSION
from arche.pool.api import PoolApi
from arche.pool.backoff import ExponentialBackoff, FixedBackoff, make_backoff
from arche.pool.errors import PoolClosedError, PoolError, PoolFullError, TaskTimeoutError
from arche.pool.handle import TaskHandle
from arche.pool.models import (
    EventKind,
    Lane,
    PoolStats,
    TaskEvent,
    TaskInfo,
    TaskOptions,
    TaskState,
)
from arche.pool.observers import LogObserver, RecentTasks, StatsCollector
from arche.pool.properties import PoolConfig
from arche.pool.protocols import (
    BackoffStrategy,
    PoolObserver,
    PoolProtocol,
    PoolSettings,
    StatsCodec,
    Submitter,
)
from arche.pool.serialization import JsonStatsCodec
from arche.pool.service import Pool, PoolView, is_async_callable

__version__ = VERSION

__all__ = [
    "NAME",
    "BackoffStrategy",
    "EventKind",
    "ExponentialBackoff",
    "FixedBackoff",
    "JsonStatsCodec",
    "Lane",
    "LogObserver",
    "Pool",
    "PoolApi",
    "PoolClosedError",
    "PoolConfig",
    "PoolError",
    "PoolFullError",
    "PoolObserver",
    "PoolProtocol",
    "PoolSettings",
    "PoolStats",
    "PoolView",
    "RecentTasks",
    "StatsCodec",
    "StatsCollector",
    "Submitter",
    "TaskEvent",
    "TaskHandle",
    "TaskInfo",
    "TaskOptions",
    "TaskState",
    "TaskTimeoutError",
    "is_async_callable",
    "make_backoff",
]
