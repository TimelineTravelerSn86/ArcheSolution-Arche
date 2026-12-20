"""Runs against a real Redis (``devenv up`` starts one). Skipped when the ``redis`` package is
missing or the server is unreachable. Set ``ARCHE_TEST_REDIS_URL`` to point elsewhere."""

import asyncio
import os

import pytest

pytest.importorskip("redis")

from arche.engine import Engine
from arche.engine.presets import standard
from arche.ext.redis import RedisApi, RedisProtocol
from arche.settings import EnvSource, SettingsApi

URL = os.environ.get("ARCHE_TEST_REDIS_URL", "redis://localhost:6379/15")


def _build(extra_env=None) -> tuple[Engine, SettingsApi]:
    environ = {"ARCHE_LOG_CONSOLE": "false", "ARCHE_REDIS_URL": URL, **(extra_env or {})}
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    engine = standard(settings=settings_api).use(RedisApi())  # the real factory: redis.asyncio
    return engine, settings_api


async def _reachable() -> bool:
    import redis.asyncio as aioredis

    client = aioredis.Redis.from_url(URL, socket_connect_timeout=1)
    try:
        return bool(await client.ping())
    except Exception:
        return False
    finally:
        await client.aclose()


@pytest.mark.integration
def test_the_real_client_connects_round_trips_a_value_and_closes():
    async def main():
        if not await _reachable():
            pytest.skip(f"no redis at {URL}")
        engine, _settings = _build()
        async with engine:
            redis = engine.get(RedisProtocol)
            await redis.client.set("arche:test", "hello", ex=30)
            assert await redis.client.get("arche:test") == "hello"  # decode_responses default
            assert (await engine.health()).ok
            await redis.client.delete("arche:test")

    asyncio.run(main())


@pytest.mark.integration
def test_changing_the_url_at_runtime_swaps_in_a_working_client():
    async def main():
        if not await _reachable():
            pytest.skip(f"no redis at {URL}")
        engine, settings_api = _build()
        async with engine:
            redis = engine.get(RedisProtocol)
            first = redis.client
            settings_api.settings.set("redis_max_connections", 3)
            for _ in range(200):
                if redis.client is not first:
                    break
                await asyncio.sleep(0.01)
            assert redis.client is not first and await redis.ping() >= 0

    asyncio.run(main())


@pytest.mark.integration
def test_an_unreachable_server_fails_start_up_with_a_clean_error():
    from arche.engine import LifecycleError

    async def main():
        engine, _settings = _build(
            {
                "ARCHE_REDIS_URL": "redis://:s3cret@127.0.0.1:1/0",
                "ARCHE_REDIS_CONNECT_TIMEOUT": "0.3",
            }
        )
        with pytest.raises(LifecycleError) as info:
            await engine.start()
        assert "s3cret" not in str(info.value)

    asyncio.run(main())
