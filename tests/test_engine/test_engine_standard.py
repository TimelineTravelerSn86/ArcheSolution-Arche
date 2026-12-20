"""The engine with the three real modules: settings, logging and the pool."""

import asyncio
import time

from arche.core import Status
from arche.engine import Engine, EngineState, ExtensionState
from arche.engine.presets import standard
from arche.logging import LogApi, LoggerProtocol, MemorySink
from arche.pool import PoolApi, PoolProtocol
from arche.settings import EnvSource, SettingsApi, SettingsProtocol

FAST = {
    "ARCHE_POOL_BACKOFF": "fixed",
    "ARCHE_POOL_BACKOFF_BASE": "0.001",
    "ARCHE_POOL_BACKOFF_JITTER": "0",
}


def run(coro):
    return asyncio.run(coro)


def build(env=None):
    environ = {"ARCHE_LOG_CONSOLE": "false", **(env or {})}
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    return standard(settings=settings_api), settings_api


def test_the_standard_composition_wires_settings_first_and_connects_logging_late_to_settings():
    engine, _ = build()
    plan = engine.wire()
    assert plan.order == ("arche.settings", "arche.logging", "arche.pool")
    assert [(e.consumer, e.provider, e.protocol.__name__) for e in plan.late] == [
        ("arche.settings", "arche.logging", "LoggerProtocol")
    ]
    rows = {i.name: i for i in engine.describe()}
    assert set(rows["arche.settings"].provides) >= {
        "SettingsProtocol",
        "LoggingSettings",
        "PoolSettings",
    }
    assert rows["arche.pool"].optional == ("PoolSettings", "LoggerProtocol")


def test_logging_is_configured_from_settings_even_though_settings_logs_through_logging():
    from arche.logging import Level

    engine, settings_api = build({"ARCHE_LOG_LEVEL": "warning"})
    engine.wire()
    root = engine.get(LoggerProtocol)
    assert root.config.level is Level.WARNING  # logging read its level from settings
    memory = MemorySink()
    root.add_sink(memory)
    settings_api.settings.set(
        "log_level", "error"
    )  # ...and settings changes are logged via logging
    settings_api.settings.set("pool_retries", 1)
    assert root.config.level is Level.ERROR


def test_the_engine_itself_logs_through_logging_under_its_own_name():
    engine, _ = build({"ARCHE_LOG_LEVEL": "info"})
    engine.wire()
    memory = MemorySink()
    engine.get(LoggerProtocol).add_sink(memory)

    async def main():
        async with engine:
            pass

    run(main())
    engine_lines = [r.message for r in memory.records if r.logger == "arche.engine"]
    assert (
        engine_lines[:2] == ["engine starting", "engine started"]
        and "engine stopping" in engine_lines
    )


def test_a_setting_changed_while_running_reaches_the_pool_through_the_engine():
    engine, settings_api = build(FAST)
    calls = []

    def always():
        calls.append(1)
        raise ValueError

    async def main():
        async with engine:
            pool = engine.get(PoolProtocol)
            try:
                await pool.run(always)
            except ValueError:
                pass
            first = len(calls)
            settings_api.settings.set("pool_retries", 2)
            calls.clear()
            try:
                await pool.run(always)
            except ValueError:
                pass
            return first, len(calls)

    assert run(main()) == (1, 3)


def test_health_covers_every_module_and_reflects_the_pool_shutting_down():
    engine, _ = build()

    async def main():
        async with engine:
            report = await engine.health()
            engine.get(PoolProtocol).shutdown(wait=False)
            await asyncio.sleep(0.05)
            broken = await engine.health()
        return report, broken

    report, broken = run(main())
    assert report.ok and set(report.components) == {"arche.settings", "arche.logging", "arche.pool"}
    assert broken.status is Status.DOWN and broken.components["arche.pool"].status is Status.DOWN
    assert broken.components["arche.logging"].status is Status.OK


def test_the_pool_shares_the_engines_event_loop_and_stops_cleanly_with_it():
    engine, _ = build()

    async def main():
        loop = asyncio.get_running_loop()
        async with engine:
            pool = engine.get(PoolProtocol)
            assert pool.runs_on(loop)

            async def here():
                return asyncio.get_running_loop() is loop

            assert await pool.run(here) is True
        return pool

    pool = run(main())
    assert pool.closed and engine.state is EngineState.STOPPED
    assert {i.state for i in engine.describe()} == {ExtensionState.STOPPED}


def test_wire_only_script_use_still_releases_the_pool_on_stop():
    engine, _ = build()
    engine.wire()
    pool = engine.get(PoolProtocol)
    assert pool.submit(lambda: 6 * 7).result(5) == 42  # threads now exist, though never "started"
    run(engine.stop())
    assert pool.closed and pool.stats().workers >= 1


def test_registering_in_the_wrong_order_still_works_but_is_visible_in_the_plan():
    settings_api = SettingsApi(sources=[EnvSource(environ={"ARCHE_LOG_CONSOLE": "false"})])
    engine = Engine()
    engine.use(LogApi()).use(settings_api).use(
        PoolApi()
    )  # logging first: it cannot see settings yet
    plan = engine.wire()
    assert plan.order[:2] == ("arche.logging", "arche.settings")
    assert [(e.consumer, e.provider) for e in plan.late] == [("arche.logging", "arche.settings")]
    assert engine.get(SettingsProtocol) is settings_api.settings


def test_startup_and_shutdown_are_fast_and_leave_no_threads_behind():
    import threading

    before = {t.name for t in threading.enumerate()}
    engine, _ = build()
    started = time.monotonic()

    async def main():
        async with engine:
            await engine.get(PoolProtocol).run(lambda: 1)

    run(main())
    assert time.monotonic() - started < 2
    time.sleep(0.2)
    leaked = {t.name for t in threading.enumerate()} - before
    assert not [name for name in leaked if name.startswith("arche")]
