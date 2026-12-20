"""Example: one Engine registers and runs an optional extension (Redis).

Nix Studio does not use Redis; this shows how an extension plugs into the same Engine.

uv run python examples/redis_demo.py                    # needs redis (devenv --profile redis up)
DEMO_FAKE_REDIS=1 uv run python examples/redis_demo.py  # no server: an in-memory stand-in
"""

import asyncio
import os
from pathlib import Path

from arche.engine import Engine, LifecycleError
from arche.engine.presets import standard
from arche.ext.redis import RedisApi, RedisProtocol
from arche.pool import PoolProtocol
from arche.settings import SettingsApi, SettingsOptions, SettingsProtocol

CONFIG = Path(__file__).with_name("redis_demo.toml")


# -- the one place that says what the system is made of -------------------------------------
def build_engine() -> Engine:
    settings = SettingsApi(options=SettingsOptions.of(config_file=CONFIG))
    engine = standard(settings=settings)  # settings, logging and the pool, in the right order
    engine.use(RedisApi(factory=InMemoryFactory() if os.environ.get("DEMO_FAKE_REDIS") else None))
    return engine


# -- a stand-in so the example runs without a server (never used in real code) --------------
class InMemoryClient:
    def __init__(self) -> None:
        self.data: dict[str, int] = {}

    async def ping(self) -> bool:
        return True

    async def incr(self, key: str) -> int:
        self.data[key] = self.data.get(key, 0) + 1
        return self.data[key]

    async def aclose(self) -> None:
        pass


class InMemoryFactory:
    def create(self, config: object) -> InMemoryClient:
        return InMemoryClient()


async def main() -> None:
    engine = build_engine()

    async with engine:  # wires, then starts providers-first; stops consumers-first on exit
        print("start order:", " -> ".join(engine.plan.order))
        settings = engine.get(SettingsProtocol)  # ask the engine, not SettingsApi.settings

        redis = engine.get(RedisProtocol)
        print("redis:", redis.status, redis.url)
        if redis.status.value == "ok":
            print("hits:", await redis.client.incr("hits"))

        # the pool shares this event loop, so coroutines can use the same redis client
        async def bump() -> int:
            return await engine.get(RedisProtocol).client.incr("hits")

        if redis.status.value == "ok":
            print("hits via pool:", await engine.get(PoolProtocol).run(bump))

        # change a setting while running: the redis client is rebuilt by itself
        settings.set("redis_max_connections", 20)
        await asyncio.sleep(0.1)

        report = await engine.health()
        print("health:", report.status, {n: str(h.status) for n, h in report.components.items()})


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except LifecycleError as error:
        name, cause = error.errors[0]
        raise SystemExit(
            f"could not start {name}: {cause}\n"
            "hint: start redis with `devenv --profile redis up`, or set `required = false` "
            "under [redis] in examples/redis_demo.toml to start without it, or run with "
            "DEMO_FAKE_REDIS=1"
        ) from None
