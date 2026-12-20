"""Every contract of the redis extension."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from arche.core import Status

if TYPE_CHECKING:
    from arche.ext.redis.properties import RedisConfig

#: Runs ``fn`` in the background and returns a function that cancels it.
Spawner = Callable[[Callable[[], Awaitable[None]], str], Callable[[], None]]


@runtime_checkable
class RedisSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``RedisConfig`` defaults)."""

    @property
    def redis_url(self) -> str: ...

    @property
    def redis_max_connections(self) -> int: ...

    @property
    def redis_connect_timeout(self) -> float: ...

    @property
    def redis_socket_timeout(self) -> float: ...

    @property
    def redis_decode_responses(self) -> bool: ...

    @property
    def redis_health_interval(self) -> float: ...

    @property
    def redis_required(self) -> bool: ...

    @property
    def redis_reconnect_on_change(self) -> bool: ...


@runtime_checkable
class ClientFactory(Protocol):
    """Builds the async client. Swap it to use another library or a fake in tests."""

    def create(self, config: RedisConfig) -> Any: ...


@runtime_checkable
class RedisProtocol(Protocol):
    """What other modules and handlers depend on."""

    @property
    def client(self) -> Any:
        """The async client. Fetch it each time you need it: it is replaced on reconnect."""
        ...

    @property
    def status(self) -> Status: ...

    @property
    def url(self) -> str:
        """The connection URL with any password hidden."""
        ...

    async def ping(self) -> float:
        """Round-trip time in seconds; raises if redis does not answer."""
        ...

    async def reconnect(self) -> None: ...
