import asyncio
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from arche.core import Status, protocol_members
from arche.ext.redis import (
    RedisConfig,
    RedisConnectionError,
    RedisNotStartedError,
    RedisProtocol,
    RedisService,
    RedisSettings,
    RedisUnavailableError,
    close_client,
    task_spawner,
)
from arche.ext.redis.adapters.redis_py import RedisPyFactory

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
    def __init__(self, *, fail=False):
        self.fail, self.pings, self.closed = fail, 0, False

    async def ping(self):
        self.pings += 1
        if self.fail:
            raise ConnectionError(f"cannot connect to {SECRET_URL}")
        return True

    async def aclose(self):
        self.closed = True


class FakeFactory:
    def __init__(self, *clients):
        self._queue = list(clients)
        self.created, self.configs = [], []

    def create(self, config):
        client = self._queue.pop(0) if self._queue else FakeClient()
        self.created.append(client)
        self.configs.append((config.url, config.max_connections, config.decode_responses))
        return client


class FakeLog:
    def __init__(self):
        self.records = []

    def _add(self, level, message, fields):
        self.records.append((level, message, fields))

    def debug(self, message, *a, exc_info=None, **f):
        self._add("debug", message, f)

    def info(self, message, *a, exc_info=None, **f):
        self._add("info", message, f)

    def warning(self, message, *a, exc_info=None, **f):
        self._add("warning", message, f)

    def error(self, message, *a, exc_info=None, **f):
        self._add("error", message, f)

    def messages(self, level=None):
        return [m for lv, m, _ in self.records if level is None or lv == level]

    def fields(self, message):
        return next(f for _, m, f in self.records if m == message)


def service_for(factory, log=None, **settings):
    defaults = {"redis_health_interval": 0.0}
    config = RedisConfig(SimpleNamespace(**{**defaults, **settings}))
    return RedisService(config, factory, logger=log)


# -- settings ---------------------------------------------------------------------------
def test_config_defaults_and_partial_sources():
    cfg = RedisConfig(None)
    assert (cfg.url, cfg.max_connections, cfg.decode_responses) == (
        "redis://localhost:6379/0",
        10,
        True,
    )
    assert (cfg.required, cfg.reconnect_on_change, cfg.health_interval) == (True, True, 15.0)
    live = SimpleNamespace(redis_url=" rediss://h:1/0 ", redis_max_connections="3")
    cfg = RedisConfig(live)
    assert (cfg.url, cfg.max_connections) == ("rediss://h:1/0", 3)
    live.redis_url = "redis://other/1"
    assert cfg.url == "redis://other/1"


def test_config_keys_and_the_protocol_cannot_drift_apart():
    assert {ref.key for ref in RedisConfig.specs()} == set(protocol_members(RedisSettings))
    assert all(ref.doc for ref in RedisConfig.specs())


def test_a_url_without_a_scheme_is_rejected_by_the_cast():
    with pytest.raises(ValueError, match="URL"):
        RedisConfig(SimpleNamespace(redis_url="localhost:6379")).url


# -- connecting -------------------------------------------------------------------------
def test_nothing_is_usable_before_connect_and_the_url_is_always_redacted():
    service = service_for(FakeFactory(), redis_url=SECRET_URL)
    assert service.status is Status.DOWN and service.url == "redis://:***@cache.internal:6379/2"
    with pytest.raises(RedisNotStartedError):
        service.client
    with pytest.raises(RedisNotStartedError):
        run(service.ping())


def test_connect_pings_reports_status_and_hands_out_the_client():
    factory = FakeFactory()
    log = FakeLog()
    service = service_for(factory, log, redis_url=SECRET_URL)

    async def main():
        await service.connect()
        assert service.client is factory.created[0] and service.status is Status.OK
        assert service.latency is not None and await service.ping() >= 0
        await service.close()

    run(main())
    assert factory.created[0].pings == 2 and factory.created[0].closed
    assert "s3cret" not in repr(log.records)
    assert log.fields("redis connected")["url"] == "redis://:***@cache.internal:6379/2"


def test_a_required_redis_that_cannot_be_reached_fails_start_up_without_leaking_the_password():
    client = FakeClient(fail=True)
    service = service_for(FakeFactory(client), FakeLog(), redis_url=SECRET_URL)
    with pytest.raises(RedisConnectionError) as info:
        run(service.connect())
    assert "s3cret" not in str(info.value) and "cache.internal" in str(info.value)
    assert client.closed and service.last_error and "s3cret" not in service.last_error
    with pytest.raises(RedisNotStartedError):
        service.client


def test_an_optional_redis_starts_down_and_the_monitor_brings_it_up_when_it_recovers():
    client = FakeClient(fail=True)
    log = FakeLog()
    service = service_for(
        FakeFactory(client), log, redis_required=False, redis_health_interval=0.01
    )

    async def main():
        await service.connect()
        assert service.status is Status.DOWN and service.client is client
        client.fail = False
        await wait_async(lambda: service.status is Status.OK)
        await service.close()

    run(main())
    assert "redis is back" in log.messages("info")
    assert (
        log.messages("error").count(
            "redis unreachable; continuing without it (redis_required is false)"
        )
        == 1
    )


def test_status_changes_are_logged_once_per_transition_not_once_per_probe():
    client = FakeClient()
    log = FakeLog()
    service = service_for(FakeFactory(client), log)

    async def main():
        await service.connect()
        client.fail = True
        for _ in range(4):
            assert await service.check() is Status.DOWN
        assert log.messages("warning").count("redis is down") == 1
        client.fail = False
        assert await service.check() is Status.OK
        assert await service.check() is Status.OK
        await service.close()

    run(main())
    assert log.messages("info").count("redis is back") == 1 and "s3cret" not in repr(log.records)


def test_the_monitor_pings_on_the_configured_interval_and_follows_live_changes():
    client = FakeClient()
    settings = SimpleNamespace(redis_health_interval=0.0)
    service = RedisService(RedisConfig(settings), FakeFactory(client))

    async def main():
        await service.connect()
        before = client.pings
        await asyncio.sleep(0.05)
        assert client.pings == before  # interval 0: probing is off
        settings.redis_health_interval = 0.01
        await wait_async(lambda: client.pings > before + 2, timeout=5)
        await service.close()

    run(main())


# -- reconnecting -----------------------------------------------------------------------
def test_reconnect_builds_a_client_from_the_current_settings_and_closes_the_old_one():
    settings = SimpleNamespace(redis_health_interval=0.0, redis_url="redis://one/0")
    factory = FakeFactory()
    service = RedisService(RedisConfig(settings), factory)

    async def main():
        await service.connect()
        first = service.client
        settings.redis_url = "redis://two/1"
        await service.reconnect()
        assert service.client is factory.created[1] and service.client is not first
        await service.close()
        return first

    first = run(main())
    assert first.closed and [c[0] for c in factory.configs] == ["redis://one/0", "redis://two/1"]


def test_a_failed_reconnect_keeps_the_working_client_and_says_why():
    bad = FakeClient(fail=True)
    factory = FakeFactory(FakeClient(), bad)
    log = FakeLog()
    service = service_for(factory, log, redis_url=SECRET_URL)

    async def main():
        await service.connect()
        working = service.client
        with pytest.raises(RedisConnectionError) as info:
            await service.reconnect()
        assert service.client is working and service.status is Status.OK
        assert bad.closed and not working.closed and "s3cret" not in str(info.value)
        await service.close()

    run(main())
    assert "redis reconnect failed, keeping the current client" in log.messages("error")


def test_settings_changes_from_other_threads_are_coalesced_into_few_reconnects():
    factory = FakeFactory()
    service = service_for(factory)

    async def main():
        await service.connect()
        threads = [threading.Thread(target=service.request_reconnect) for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        await wait_async(lambda: len(factory.created) >= 2)
        await asyncio.sleep(0.05)
        await service.close()

    run(main())
    assert 2 <= len(factory.created) <= 4  # not 11: bursts collapse


def test_request_reconnect_is_harmless_before_connect_and_after_close():
    service = service_for(FakeFactory())
    service.request_reconnect()

    async def main():
        await service.connect()
        await service.close()
        service.request_reconnect()

    run(main())


# -- closing and health -----------------------------------------------------------------
def test_close_stops_the_monitor_closes_the_client_and_is_idempotent():
    client = FakeClient()
    service = service_for(FakeFactory(client), redis_health_interval=0.01)

    async def main():
        await service.connect()
        await asyncio.sleep(0.03)
        await service.close()
        pings = client.pings
        await asyncio.sleep(0.05)
        assert client.pings == pings  # the monitor really stopped
        await service.close()

    run(main())
    assert client.closed and service.status is Status.DOWN
    with pytest.raises(RedisNotStartedError):
        service.client


def test_health_probes_live_and_never_includes_the_password():
    client = FakeClient()
    service = service_for(FakeFactory(client), redis_url=SECRET_URL)

    async def main():
        assert (await service.health()).status is Status.DOWN  # not connected yet
        await service.connect()
        up = await service.health()
        client.fail = True
        down = await service.health()
        await service.close()
        return up, down

    up, down = run(main())
    assert up.status is Status.OK and up.data["url"] == "redis://:***@cache.internal:6379/2"
    assert up.data["latency_ms"] is not None
    assert down.status is Status.DOWN and "s3cret" not in repr(down)


def test_a_slow_redis_is_cut_off_by_the_socket_timeout():
    class Slow(FakeClient):
        async def ping(self):
            await asyncio.sleep(5)

    service = service_for(
        FakeFactory(Slow()), redis_socket_timeout=0.05, redis_connect_timeout=0.05
    )
    started = time.monotonic()
    with pytest.raises(RedisConnectionError):
        run(service.connect())
    assert time.monotonic() - started < 2


# -- helpers and the real adapter -------------------------------------------------------
def test_close_client_handles_aclose_close_sync_and_nothing():
    calls = []

    class A:
        async def aclose(self):
            calls.append("aclose")

    class B:
        async def close(self):
            calls.append("close-async")

    class C:
        def close(self):
            calls.append("close-sync")

    async def main():
        for client in (A(), B(), C(), object()):
            await close_client(client)

    run(main())
    assert calls == ["aclose", "close-async", "close-sync"]


def test_task_spawner_runs_in_the_background_and_returns_a_canceller():
    seen = []

    async def worker():
        try:
            await asyncio.sleep(60)
        finally:
            seen.append("cancelled")

    async def main():
        cancel = task_spawner(worker, "w")
        await asyncio.sleep(0.01)
        cancel()
        await asyncio.sleep(0.01)

    run(main())
    assert seen == ["cancelled"]


def test_the_real_factory_explains_a_missing_package(monkeypatch):
    monkeypatch.setitem(sys.modules, "redis", None)
    monkeypatch.setitem(sys.modules, "redis.asyncio", None)
    with pytest.raises(RedisUnavailableError, match="pip install redis"):
        RedisPyFactory().create(RedisConfig(None))


def test_the_real_factory_passes_settings_to_redis_py_without_needing_it_installed(monkeypatch):
    captured = {}

    class Redis:
        @staticmethod
        def from_url(url, **options):
            captured.update(url=url, **options)
            return "client"

    package = SimpleNamespace(asyncio=SimpleNamespace(Redis=Redis))
    monkeypatch.setitem(sys.modules, "redis", package)
    monkeypatch.setitem(sys.modules, "redis.asyncio", package.asyncio)
    cfg = RedisConfig(
        SimpleNamespace(
            redis_url="redis://h/1",
            redis_max_connections=7,
            redis_decode_responses=False,
            redis_socket_timeout=0,
        )
    )
    assert RedisPyFactory().create(cfg) == "client"
    assert captured == {
        "url": "redis://h/1",
        "max_connections": 7,
        "decode_responses": False,
        "socket_connect_timeout": 5.0,
    }  # socket_timeout 0 means "no limit": omitted
    assert isinstance(RedisService(cfg, FakeFactory()), RedisProtocol)
