"""The module's port: provides a pool, receives settings and a logger (both optional)."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Iterable, Mapping
from typing import cast

from arche.core import Connector, Handle, Health, ModuleSpec, SettingsSwitch
from arche.logging.protocols import LoggerProtocol
from arche.pool._meta import NAME, VERSION
from arche.pool.adapters.sqlite_history import SqliteHistory
from arche.pool.errors import PoolError
from arche.pool.properties import PoolConfig
from arche.pool.protocols import PoolObserver, PoolProtocol, PoolSettings
from arche.pool.service import Pool


class PoolApi(Connector):
    """Connection point of ``arche.pool``.

    Providing side: ``provided()`` offers a ``PoolProtocol``. Receiving side: ``connect()``
    accepts ``PoolSettings`` and ``LoggerProtocol``, both optional, in any order and at any
    time. The pool is created lazily and never rebuilt, so unlike the logger it is safe to
    hand out before settings are connected::

        pool_api = PoolApi()
        pool_api.connect({**settings_api.provided(), **log_api.provided()})
        pool = pool_api.pool
    """

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(PoolProtocol,),
        optional=(PoolSettings, LoggerProtocol),
    )
    sections = ((PoolConfig, PoolSettings),)

    def __init__(
        self, settings: PoolSettings | None = None, *, observers: Iterable[PoolObserver] = ()
    ) -> None:
        self._switch = SettingsSwitch(settings)
        self._observers = tuple(observers)
        self._logger: LoggerProtocol | None = None
        self._pool: Pool | None = None
        self._history: SqliteHistory | None = None
        self._lock = threading.Lock()

    @property
    def pool(self) -> Pool:
        """The pool, built on first use (no threads start until work is submitted)."""
        with self._lock:
            if self._pool is None:
                self._pool = self._build()
            return self._pool

    def _build(self) -> Pool:
        config = PoolConfig(self._switch)
        pool = Pool(self._switch, observers=self._observers)
        if config.history_path:
            self._history = SqliteHistory(config.history_path, max_rows=config.history_max_rows)
            pool.subscribe(self._history)
        if self._logger is not None:
            pool.attach_logger(self._logger.child("pool"))
        return pool

    def connect(self, dependencies: Mapping[type, object]) -> None:
        settings = dependencies.get(PoolSettings)
        if settings is not None:
            self._switch.point_to(settings)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            with self._lock:
                pool = self._pool
            if pool is not None:
                pool.attach_logger(self._logger.child("pool"))

    def provided(self) -> Mapping[type, object]:
        return {PoolProtocol: self.pool}

    def handles(self) -> tuple[Handle, ...]:
        return self.spec.handles()

    async def start(self) -> None:
        """Called by an engine inside the host's event loop: let coroutines run on that loop
        (``pool_loop = "auto"``), so they can share its connections and clients."""
        pool = self.pool
        if PoolConfig(self._switch).loop != "auto":
            return
        with contextlib.suppress(PoolError):  # the lane was already running elsewhere: keep it
            pool.bind_loop(asyncio.get_running_loop())

    async def stop(self) -> None:
        await asyncio.to_thread(self.close)

    def health(self) -> Health:
        with self._lock:
            pool = self._pool
        if pool is None:
            return Health.down("pool is not running")
        stats = pool.stats()
        data = stats.to_dict()
        if stats.closed:
            return Health.down("pool is shut down", **data)
        return Health.ok(f"{stats.running} running, {stats.pending} waiting", **data)

    def close(self) -> None:
        """Shut the pool down (waiting for running work) and close the history file."""
        with self._lock:
            pool, history = self._pool, self._history
            self._pool = self._history = None
        if pool is not None:
            pool.shutdown()
        if history is not None:
            history.close()
