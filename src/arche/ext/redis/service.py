"""The redis service: owns the client, watches it, and rebuilds it when settings change."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
from collections.abc import Awaitable, Callable
from typing import Any

from arche.core import DeferredLogger, Health, LogTarget, Status, redact_url
from arche.ext.redis.errors import RedisConnectionError, RedisNotStartedError
from arche.ext.redis.properties import RedisConfig
from arche.ext.redis.protocols import ClientFactory, Spawner


def task_spawner(fn: Callable[[], Awaitable[None]], name: str) -> Callable[[], None]:
    """Run ``fn`` as a plain asyncio task on the current loop."""

    async def run() -> None:
        await fn()

    task = asyncio.get_running_loop().create_task(run(), name=name)

    def cancel() -> None:
        task.cancel()

    return cancel


async def close_client(client: Any) -> None:
    """Close a client whichever way the library spells it (``aclose`` or ``close``)."""
    closer = getattr(client, "aclose", None) or getattr(client, "close", None)
    if closer is None:
        return
    result = closer()
    if inspect.isawaitable(result):
        await result


def _safe(error: BaseException) -> str:
    """``repr(error)`` with any URL password removed."""
    return redact_url(repr(error))


class RedisService:
    """Implements ``RedisProtocol``. Nothing connects until ``connect()``."""

    def __init__(
        self,
        config: RedisConfig,
        factory: ClientFactory,
        *,
        logger: LogTarget | None = None,
        spawner: Spawner = task_spawner,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._config = config
        self._factory = factory
        self._spawn = spawner
        self._clock = clock
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)
        self._client: Any = None
        self._status = Status.DOWN
        self._latency: float | None = None
        self._last_error: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._cancel_monitor: Callable[[], None] | None = None
        self._reconnect_task: asyncio.Future[None] | None = None
        self._again = False

    # -- RedisProtocol --------------------------------------------------------------
    @property
    def client(self) -> Any:
        if self._client is None:
            raise RedisNotStartedError("redis is not started (is the extension in the engine?)")
        return self._client

    @property
    def status(self) -> Status:
        return self._status

    @property
    def url(self) -> str:
        return redact_url(self._config.url)

    @property
    def latency(self) -> float | None:
        """Seconds the last successful ping took."""
        return self._latency

    @property
    def last_error(self) -> str | None:
        return self._last_error

    async def ping(self) -> float:
        return await self._ping(self.client, self._config.socket_timeout)

    async def reconnect(self) -> None:
        """Build a new client from the current settings and swap it in. If the new one cannot
        reach redis the current client is kept and ``RedisConnectionError`` is raised."""
        config = self._config
        self._log.info("redis reconnecting", url=self.url)
        fresh = self._factory.create(config)
        try:
            latency = await self._ping(fresh, config.connect_timeout)
        except Exception as exc:
            await close_client(fresh)
            self._last_error = _safe(exc)
            self._log.error(
                "redis reconnect failed, keeping the current client",
                url=self.url,
                error=self._last_error,
            )
            raise RedisConnectionError(f"cannot reach redis at {self.url}: {_safe(exc)}") from exc
        previous, self._client = self._client, fresh
        self._latency, self._last_error, self._status = latency, None, Status.OK
        if previous is not None:
            await close_client(previous)  # commands still running on it may fail
        self._log.info("redis reconnected", url=self.url, latency_ms=self._ms(latency))

    # -- lifecycle ------------------------------------------------------------------
    def use_spawner(self, spawner: Spawner) -> None:
        self._spawn = spawner

    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    async def connect(self) -> None:
        self._loop = asyncio.get_running_loop()
        config = self._config
        self._log.debug("redis connecting", url=self.url)
        client = self._factory.create(config)
        try:
            latency = await self._ping(client, config.connect_timeout)
        except Exception as exc:
            self._last_error = _safe(exc)
            if config.required:
                await close_client(client)
                self._log.error("redis connection failed", url=self.url, error=self._last_error)
                raise RedisConnectionError(
                    f"cannot reach redis at {self.url}: {_safe(exc)}"
                ) from exc
            self._log.error(
                "redis unreachable; continuing without it (redis_required is false)",
                url=self.url,
                error=self._last_error,
            )
        else:
            self._latency, self._status = latency, Status.OK
            self._log.info("redis connected", url=self.url, latency_ms=self._ms(latency))
        self._client = client
        if self._cancel_monitor is None:
            self._cancel_monitor = self._spawn(self._monitor, "redis-monitor")

    async def close(self) -> None:
        if self._cancel_monitor is not None:
            self._cancel_monitor()
            self._cancel_monitor = None
        task, self._reconnect_task = self._reconnect_task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        client, self._client = self._client, None
        self._status = Status.DOWN
        self._loop = None
        if client is not None:
            await close_client(client)
            self._log.info("redis closed", url=self.url)

    # -- health ---------------------------------------------------------------------
    async def check(self) -> Status:
        """Ping once, update the status, and log when it changes."""
        client = self._client
        if client is None:
            return Status.DOWN
        try:
            latency = await self._ping(client, self._config.socket_timeout)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._last_error = _safe(exc)
            if self._status is Status.OK:
                self._log.warning("redis is down", url=self.url, error=self._last_error)
            self._status = Status.DOWN
        else:
            if self._status is not Status.OK:
                self._log.info("redis is back", url=self.url, latency_ms=self._ms(latency))
            self._latency, self._last_error, self._status = latency, None, Status.OK
        return self._status

    async def health(self) -> Health:
        if self._client is None:
            return Health.down("not connected", url=self.url)
        await self.check()
        data: dict[str, object] = {"url": self.url, "latency_ms": self._ms(self._latency)}
        if self._status is Status.OK:
            return Health.ok("", **data)
        return Health.down(self._last_error or "no answer", **data)

    async def _monitor(self) -> None:
        while True:
            interval = self._config.health_interval  # read live: 0 pauses probing
            await asyncio.sleep(interval if interval > 0 else 1.0)
            if interval > 0:
                await self.check()

    # -- reacting to settings changes -----------------------------------------------
    def request_reconnect(self) -> None:
        """Rebuild the client soon. Safe to call from any thread; bursts are coalesced."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):  # the loop closed in between
            loop.call_soon_threadsafe(self._schedule_reconnect)

    def _schedule_reconnect(self) -> None:  # runs on the loop
        if self._reconnect_task is not None and not self._reconnect_task.done():
            self._again = True
            return
        self._reconnect_task = asyncio.ensure_future(self._reconnect_until_current())

    async def _reconnect_until_current(self) -> None:
        while True:
            self._again = False
            with contextlib.suppress(RedisConnectionError):  # already logged; old client kept
                await self.reconnect()
            if not self._again:
                return

    # -- internals ------------------------------------------------------------------
    async def _ping(self, client: Any, timeout: float) -> float:
        started = self._clock()
        if timeout > 0:
            await asyncio.wait_for(client.ping(), timeout)
        else:
            await client.ping()
        return self._clock() - started

    @staticmethod
    def _ms(seconds: float | None) -> float | None:
        return None if seconds is None else round(seconds * 1000, 3)
