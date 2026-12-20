"""Redis as a first real extension: settings, logging and the pool, all wired by the engine."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from arche.core import Connector, ModuleSpec, Status
from arche.engine import Engine, EngineState, LifecycleError
from arche.engine.presets import standard
from arche.ext.redis import RedisApi, RedisProtocol, RedisSettings, RedisUnavailableError
from arche.logging import LoggerProtocol, MemorySink
from arche.pool import PoolProtocol
from arche.settings import EnvSource, SettingsApi

SECRET_URL = "redis://:s3cret@cache.internal:6379/2"


def run(coro):
    return asyncio.run(coro)


async def wait_async(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        await asyncio.sleep(0.002)
    raise AssertionError("condition not reached in time")


class FakeClient:
    def __init__(self):
        self.fail, self.pings, self.closed = False, 0, False

    async def ping(self):
        self.pings += 1
        if self.fail:
            raise ConnectionError(f"cannot connect to {SECRET_URL}")
        return True

    async def aclose(self):
        self.closed = True


class FakeFactory:
    def __init__(self):
        self.created, self.urls = [], []

    def create(self, config):
        client = FakeClient()
        self.created.append(client)
        self.urls.append(config.url)
        return client


def build(env=None, *, redis=None, with_pool=True):
    environ = {"ARCHE_LOG_CONSOLE": "false", **(env or {})}
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    factory = FakeFactory()
    engine = standard(settings=settings_api)
    engine.use(redis or RedisApi(factory=factory))
    return engine, settings_api, factory


# -- the extension finds its services through the engine ---------------------------------
def test_the_engine_reserves_the_extensions_settings_and_wires_it_after_what_it_uses():
    engine, settings_api, _factory = build()
    plan = engine.wire()
    assert plan.order == ("arche.settings", "arche.logging", "arche.pool", "arche.ext.redis")
    keys = {
        spec.key: spec for spec in settings_api.settings.specs() if spec.key.startswith("redis_")
    }
    assert (
        len(keys) == 8
        and keys["redis_url"].annotation is str
        and keys["redis_required"].annotation is bool
    )
    assert isinstance(
        engine.get(RedisSettings), RedisSettings
    )  # a live accessor, offered by settings
    row = {info.name: info for info in engine.describe()}["arche.ext.redis"]
    assert row.provides == ("RedisProtocol",) and "PoolProtocol" in row.optional


def test_configuration_comes_from_the_settings_layers_and_the_password_stays_hidden():
    engine, settings_api, factory = build(
        {"ARCHE_REDIS_URL": SECRET_URL, "ARCHE_REDIS_MAX_CONNECTIONS": "3"}
    )

    async def main():
        async with engine:
            redis = engine.get(RedisProtocol)
            assert redis.url == "redis://:***@cache.internal:6379/2"
            why = settings_api.settings.explain("redis_url").render()
            return why

    why = run(main())
    assert factory.urls == [SECRET_URL] and "s3cret" not in why and "from: env" in why


def test_connection_events_are_logged_under_the_extensions_own_name():
    engine, _settings_api, _factory = build({"ARCHE_REDIS_URL": SECRET_URL})
    engine.wire()
    memory = MemorySink()
    engine.get(LoggerProtocol).add_sink(memory)

    async def main():
        async with engine:
            pass

    run(main())
    lines = [(r.logger, r.message) for r in memory.records]
    assert ("arche.redis", "redis connected") in lines and ("arche.redis", "redis closed") in lines
    assert "s3cret" not in repr([r.fields for r in memory.records])


# -- using the pool and the host's loop ---------------------------------------------------
def test_the_health_monitor_runs_through_the_pool_on_the_hosts_loop():
    engine, _settings_api, factory = build({"ARCHE_REDIS_HEALTH_INTERVAL": "0.01"})

    async def main():
        async with engine:
            pool = engine.get(PoolProtocol)
            assert pool.runs_on(asyncio.get_running_loop())
            await wait_async(
                lambda: pool.stats().running_async == 1
            )  # the monitor, counted by the pool
            await wait_async(lambda: factory.created[0].pings > 3)
            return pool

    pool = run(main())
    assert (
        pool.stats().cancelled == 1 and pool.stats().failed == 0
    )  # stopped with redis, not abandoned


def test_without_a_pool_the_monitor_falls_back_to_a_plain_task():
    environ = {"ARCHE_LOG_CONSOLE": "false", "ARCHE_REDIS_HEALTH_INTERVAL": "0.01"}
    factory = FakeFactory()
    engine = Engine()
    from arche.logging import LogApi

    engine.use(SettingsApi(sources=[EnvSource(environ=environ)])).use(LogApi()).use(
        RedisApi(factory=factory)
    )

    async def main():
        async with engine:
            await wait_async(lambda: factory.created[0].pings > 3)

    run(main())
    assert factory.created[0].closed


def test_with_pool_loop_own_the_monitor_is_not_sent_to_a_pool_on_another_loop():
    engine, _settings_api, factory = build(
        {"ARCHE_POOL_LOOP": "own", "ARCHE_REDIS_HEALTH_INTERVAL": "0.01"}
    )

    async def main():
        async with engine:
            pool = engine.get(PoolProtocol)
            assert not pool.runs_on(asyncio.get_running_loop())
            await wait_async(
                lambda: factory.created[0].pings > 3
            )  # still monitored, by a plain task
            return pool.stats().submitted

    assert run(main()) == 0  # nothing went to the pool: the client belongs to this loop


# -- reacting to live settings changes ------------------------------------------------------
def test_changing_the_url_at_runtime_rebuilds_the_client_and_closes_the_old_one():
    engine, settings_api, factory = build({"ARCHE_REDIS_URL": "redis://one:6379/0"})

    async def main():
        async with engine:
            redis = engine.get(RedisProtocol)
            first = redis.client
            settings_api.settings.set("redis_url", "redis://two:6379/1")
            await wait_async(lambda: len(factory.created) == 2)
            await wait_async(lambda: first.closed)
            assert redis.client is factory.created[1] and redis.status is Status.OK

    run(main())
    assert factory.urls == ["redis://one:6379/0", "redis://two:6379/1"]


def test_an_unrelated_setting_does_not_reconnect_and_the_switch_can_be_turned_off():
    engine, settings_api, factory = build()

    async def main():
        async with engine:
            settings_api.settings.set("pool_retries", 2)  # not a redis key
            settings_api.settings.set("redis_health_interval", 5)  # not a connection key
            await asyncio.sleep(0.05)
            assert len(factory.created) == 1
            settings_api.settings.set("redis_reconnect_on_change", False)
            settings_api.settings.set("redis_max_connections", 99)
            await asyncio.sleep(0.05)
            assert len(factory.created) == 1  # told not to react

    run(main())


def test_an_invalid_value_is_refused_by_settings_before_it_can_reach_redis():
    engine, settings_api, factory = build()

    async def main():
        async with engine:
            with pytest.raises(ValueError, match="redis_url"):
                settings_api.settings.set("redis_url", "not-a-url")
            assert len(factory.created) == 1

    run(main())


# -- failures and health ----------------------------------------------------------------------
def test_a_required_redis_that_is_down_stops_the_whole_engine_from_starting():
    engine, _s, factory = build()

    class Down(FakeFactory):
        def create(self, config):
            client = super().create(config)
            client.fail = True
            return client

    engine = standard(
        settings=SettingsApi(sources=[EnvSource(environ={"ARCHE_LOG_CONSOLE": "false"})])
    )
    engine.use(RedisApi(factory=Down()))

    async def main():
        with pytest.raises(LifecycleError, match="arche.ext.redis") as info:
            await engine.start()
        return info.value

    error = run(main())
    assert "s3cret" not in str(error) and engine.state is EngineState.FAILED
    assert {i.name: str(i.state) for i in engine.describe()}[
        "arche.pool"
    ] == "stopped"  # rolled back


def test_an_optional_redis_lets_the_app_start_and_health_shows_it_down_then_up():
    class Flaky(FakeFactory):
        def create(self, config):
            client = super().create(config)
            client.fail = True
            return client

    factory = Flaky()
    engine, _s, _f = build({"ARCHE_REDIS_REQUIRED": "false"}, redis=RedisApi(factory=factory))

    async def main():
        async with engine:
            down = await engine.health()
            factory.created[0].fail = False
            up = await engine.health()
            return down, up

    down, up = run(main())
    assert down.status is Status.DOWN and "s3cret" not in repr(down.to_dict())
    assert down.components["arche.ext.redis"].status is Status.DOWN
    assert (
        up.status is Status.OK and up.components["arche.ext.redis"].data["latency_ms"] is not None
    )


def test_the_default_factory_reports_a_missing_redis_package_at_startup(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "redis", None)
    monkeypatch.setitem(sys.modules, "redis.asyncio", None)
    engine = standard(
        settings=SettingsApi(sources=[EnvSource(environ={"ARCHE_LOG_CONSOLE": "false"})])
    )
    engine.use(RedisApi())

    async def main():
        with pytest.raises(LifecycleError) as info:
            await engine.start()
        return info.value

    error = run(main())
    assert isinstance(error.errors[0][1], RedisUnavailableError) and "pip install redis" in str(
        error
    )


# -- two instances, chosen by name ------------------------------------------------------------
def test_two_redis_servers_coexist_and_a_consumer_picks_one_with_bind():
    cache_factory, queue_factory = FakeFactory(), FakeFactory()
    cache = RedisApi(
        SimpleNamespace(redis_url="redis://cache:6379/0", redis_health_interval=0),
        factory=cache_factory,
        name="cache",
    )
    queue = RedisApi(
        SimpleNamespace(redis_url="redis://queue:6379/0", redis_health_interval=0),
        factory=queue_factory,
        name="queue",
    )

    class Worker(Connector):
        spec = ModuleSpec("worker", "1", (), (RedisProtocol,))
        got = None

        def provided(self):
            return {}

        def connect(self, dependencies):
            self.got = dependencies[RedisProtocol]

    worker = Worker()
    engine = standard(
        settings=SettingsApi(sources=[EnvSource(environ={"ARCHE_LOG_CONSOLE": "false"})])
    )
    engine.use(cache).use(queue).use(worker, bind={RedisProtocol: "queue"})

    async def main():
        async with engine:
            assert engine.names[-3:] == ("cache", "queue", "worker")
            assert engine.get(RedisProtocol, "cache").url == "redis://cache:6379/0"
            assert worker.got is engine.get(RedisProtocol, "queue")
            assert worker.got.url == "redis://queue:6379/0"

    run(main())
    assert cache_factory.urls == ["redis://cache:6379/0"] and queue_factory.urls == [
        "redis://queue:6379/0"
    ]
    assert cache_factory.created[0].closed and queue_factory.created[0].closed


def test_a_consumer_without_a_bind_is_told_which_providers_clash():
    a = RedisApi(SimpleNamespace(redis_url="redis://a/0"), factory=FakeFactory(), name="a")
    b = RedisApi(SimpleNamespace(redis_url="redis://b/0"), factory=FakeFactory(), name="b")

    class Worker(Connector):
        spec = ModuleSpec("worker", "1", (), (RedisProtocol,))

        def provided(self):
            return {}

        def connect(self, dependencies):
            pass

    engine = Engine().use(a).use(b).use(Worker())
    with pytest.raises(Exception, match="bind"):
        engine.wire()


def test_the_extension_keeps_working_without_an_engine_at_all():
    factory = FakeFactory()
    api = RedisApi(
        SimpleNamespace(redis_url="redis://solo:6379/0", redis_health_interval=0), factory=factory
    )

    async def main():
        await api.start()
        assert api.provided()[RedisProtocol].client is factory.created[0]
        assert (await api.health()).status is Status.OK
        await api.stop()

    run(main())
    assert factory.created[0].closed
