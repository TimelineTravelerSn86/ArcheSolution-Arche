"""The module's port: provides redis; receives settings, logging and the pool (all optional)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.ext.redis._meta import NAME, VERSION
from arche.ext.redis.adapters.redis_py import RedisPyFactory
from arche.ext.redis.properties import RedisConfig
from arche.ext.redis.protocols import ClientFactory, RedisProtocol, RedisSettings, Spawner
from arche.ext.redis.service import RedisService, task_spawner
from arche.logging.protocols import LoggerProtocol
from arche.pool.protocols import PoolProtocol
from arche.settings.protocols import SettingsProtocol

#: Changing any of these rebuilds the client (when ``redis_reconnect_on_change`` is on).
RECONNECT_KEYS = (
    "redis_url",
    "redis_max_connections",
    "redis_connect_timeout",
    "redis_socket_timeout",
    "redis_decode_responses",
)


def pool_spawner(pool: PoolProtocol) -> Spawner:
    """Run background work through the pool: bounded, counted, logged and cancelled with it.
    Only valid when the pool runs coroutines on the caller's loop (``pool.runs_on(loop)``)."""

    def spawn(fn: Callable[[], Awaitable[None]], name: str) -> Callable[[], None]:
        # no timeout, no retries: a monitor is meant to run until it is cancelled
        handle = pool.with_options(name=name, timeout=0, retries=0).submit(fn)

        def cancel() -> None:
            handle.cancel()

        return cancel

    return spawn


class RedisApi(Connector):
    """Connection point of ``arche.ext.redis``.

    Providing side: ``provided()`` offers a ``RedisProtocol``. Receiving side: ``connect()``
    accepts ``RedisSettings``, ``SettingsProtocol`` (to rebuild the client when its settings
    change), ``LoggerProtocol`` and ``PoolProtocol`` (to run the health monitor), all optional.

    A second redis (another server) needs its own settings, since ``redis_*`` keys are shared:
    ``RedisApi(settings=SimpleNamespace(redis_url=...), name="queue")``.
    """

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(RedisProtocol,),
        optional=(RedisSettings, SettingsProtocol, LoggerProtocol, PoolProtocol),
    )
    sections = ((RedisConfig, RedisSettings),)

    def __init__(
        self,
        settings: RedisSettings | object | None = None,
        *,
        factory: ClientFactory | None = None,
        name: str | None = None,
    ) -> None:
        self.name = name
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._factory = factory or RedisPyFactory()
        self._logger: LoggerProtocol | None = None
        self._pool: PoolProtocol | None = None
        self._service: RedisService | None = None
        self._unsubscribe: Callable[[], None] | None = None

    @property
    def service(self) -> RedisService:
        """The service, built on first use. Building it connects to nothing."""
        if self._service is None:
            service = RedisService(RedisConfig(self._switch), self._factory)
            if self._logger is not None:
                service.attach_logger(self._logger.child(self._log_name()))
            self._service = service
        return self._service

    def _log_name(self) -> str:
        return f"redis.{self.name}" if self.name else "redis"

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:  # explicit settings win over whatever an engine offers
            settings = dependencies.get(RedisSettings)
            if settings is not None:
                self._switch.point_to(settings)
            store = dependencies.get(SettingsProtocol)
            if store is not None and self._unsubscribe is None:
                store_protocol = cast(SettingsProtocol, store)
                self._unsubscribe = store_protocol.subscribe(self._on_change, RECONNECT_KEYS)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child(self._log_name()))
        pool = dependencies.get(PoolProtocol)
        if pool is not None:
            self._pool = cast(PoolProtocol, pool)

    def provided(self) -> Mapping[type, object]:
        return {RedisProtocol: self.service}

    def _on_change(self, change: object) -> None:
        if RedisConfig(self._switch).reconnect_on_change:
            self.service.request_reconnect()

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        service = self.service
        pool = self._pool
        # a coroutine submitted to the pool must run on THIS loop, or the client (which is
        # bound to the loop that created it) would be used from another one
        service.use_spawner(pool_spawner(pool) if pool and pool.runs_on(loop) else task_spawner)
        await service.connect()

    async def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._service is not None:
            await self._service.close()

    async def health(self) -> Health:
        return await self.service.health()
