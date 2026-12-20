"""The real client: ``redis.asyncio`` from the ``redis`` package (``pip install redis``)."""

from __future__ import annotations

from typing import Any

from arche.ext.redis.errors import RedisUnavailableError
from arche.ext.redis.properties import RedisConfig


class RedisPyFactory:
    """Implements ``ClientFactory``. The ``redis`` package is imported only when a client is
    built, so the rest of the extension works (and is testable) without it."""

    def create(self, config: RedisConfig) -> Any:
        try:
            import redis.asyncio as aioredis
        except ImportError as exc:
            raise RedisUnavailableError(
                "the 'redis' package is not installed (pip install redis)"
            ) from exc
        options: dict[str, Any] = {
            "max_connections": config.max_connections,
            "decode_responses": config.decode_responses,
        }
        if config.connect_timeout > 0:
            options["socket_connect_timeout"] = config.connect_timeout
        if config.socket_timeout > 0:
            options["socket_timeout"] = config.socket_timeout
        return aioredis.Redis.from_url(config.url, **options)
