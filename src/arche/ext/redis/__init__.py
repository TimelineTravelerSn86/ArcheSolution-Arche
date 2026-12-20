"""arche.ext.redis: an async redis client that plugs into the engine.

Uses settings for configuration (and rebuilds the client when it changes), logging for
connection events, and the pool to run its health monitor. Needs ``pip install redis`` only
for the real client (``adapters.redis_py``); everything else works with any ``ClientFactory``.
"""

from arche.ext.redis._meta import NAME, VERSION
from arche.ext.redis.api import RECONNECT_KEYS, RedisApi, pool_spawner
from arche.ext.redis.errors import (
    RedisConnectionError,
    RedisExtensionError,
    RedisNotStartedError,
    RedisUnavailableError,
)
from arche.ext.redis.properties import RedisConfig
from arche.ext.redis.protocols import ClientFactory, RedisProtocol, RedisSettings, Spawner
from arche.ext.redis.service import RedisService, close_client, task_spawner

__version__ = VERSION

__all__ = [
    "NAME",
    "RECONNECT_KEYS",
    "ClientFactory",
    "RedisApi",
    "RedisConfig",
    "RedisConnectionError",
    "RedisExtensionError",
    "RedisNotStartedError",
    "RedisProtocol",
    "RedisService",
    "RedisSettings",
    "RedisUnavailableError",
    "Spawner",
    "close_client",
    "pool_spawner",
    "task_spawner",
]
