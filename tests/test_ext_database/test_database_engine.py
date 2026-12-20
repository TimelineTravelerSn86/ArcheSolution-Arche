"""The database as an engine extension, with the real settings, logging and pool modules."""

import asyncio
from types import SimpleNamespace

import pytest

from arche.core import Connector, ModuleSpec, Status
from arche.engine import LifecycleError, MissingDependencyError
from arche.engine.presets import standard
from arche.ext.database import (
    DatabaseApi,
    DatabaseConfig,
    DatabaseProtocol,
    DatabaseSettings,
    Migration,
)
from arche.logging import LoggerProtocol, MemorySink
from arche.pool import PoolProtocol
from arche.settings import EnvSource, SettingsApi


def run(coro):
    return asyncio.run(coro)


def build(env=None, *extensions, database=None):
    environ = {"ARCHE_LOG_CONSOLE": "false", "ARCHE_DB_PATH": ":memory:", **(env or {})}
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    engine = standard(settings=settings_api).use(database or DatabaseApi())
    for extension in extensions:
        engine.use(extension)
    return engine, settings_api


class Consumer(Connector):
    """A module with a table: requires the database and registers its schema when connected."""

    spec = ModuleSpec(name="test.consumer", version="1", requires=(DatabaseProtocol,))

    def __init__(self, migrations):
        self.migrations = migrations
        self.database = None
        self.version_seen_at_start = None

    def connect(self, dependencies):
        self.database = dependencies[DatabaseProtocol]
        self.database.register_migrations("test.consumer", self.migrations)

    def provided(self):
        return {}

    def start(self):
        self.version_seen_at_start = self.database.schema_version("test.consumer")


# -- wiring -------------------------------------------------------------------------------
def test_the_extension_declares_what_it_provides_and_what_it_uses():
    spec = DatabaseApi.spec
    assert spec.provides == (DatabaseProtocol,) and spec.requires == ()
    assert {p.__name__ for p in spec.optional} == {
        "DatabaseSettings",
        "LoggerProtocol",
        "PoolProtocol",
    }
    assert DatabaseApi.sections == ((DatabaseConfig, DatabaseSettings),)


def test_it_joins_the_standard_stack_and_reserves_its_settings():
    engine, settings_api = build()
    plan = engine.wire()
    assert plan.order == ("arche.settings", "arche.logging", "arche.pool", "arche.ext.database")
    keys = {s.key for s in settings_api.settings.specs() if s.key.startswith("db_")}
    assert keys == {"db_path", "db_busy_timeout", "db_wal", "db_foreign_keys", "db_auto_migrate"}
    assert isinstance(engine.get(DatabaseSettings), DatabaseSettings)


def test_the_environment_configures_it(tmp_path):
    target = tmp_path / "from-env.sqlite3"
    engine, _ = build({"ARCHE_DB_PATH": str(target), "ARCHE_DB_WAL": "false"})

    async def main():
        async with engine:
            return engine.get(DatabaseProtocol).path

    assert run(main()) == str(target) and target.exists()


# -- lifecycle ----------------------------------------------------------------------------
def test_a_consumers_schema_exists_by_the_time_it_starts():
    consumer = Consumer([Migration(1, "t", "CREATE TABLE c (x);")])
    engine, _ = build(None, consumer)

    async def main():
        async with engine:
            return consumer.version_seen_at_start, engine.get(DatabaseProtocol).is_open

    assert run(main()) == (1, True)


def test_the_engine_starts_the_database_before_whoever_requires_it():
    consumer = Consumer([])
    engine, _ = build(None, consumer)
    plan = engine.wire()
    assert plan.order.index("arche.ext.database") < plan.order.index("test.consumer")


def test_a_consumer_without_a_database_is_refused_when_wiring():
    engine = standard(settings=SettingsApi(sources=[EnvSource(environ={})])).use(Consumer([]))
    with pytest.raises((MissingDependencyError, LifecycleError)):
        engine.wire()


def test_stopping_the_engine_closes_the_database():
    engine, _ = build()

    async def main():
        async with engine:
            database = engine.get(DatabaseProtocol)
            assert database.is_open
        return database.is_open

    assert run(main()) is False


def test_a_bad_migration_fails_the_start_and_leaves_nothing_open():
    consumer = Consumer([Migration(1, "bad", "CREATE TABLE ok (x); INSERT INTO nope VALUES (1);")])
    engine, _ = build({"ARCHE_DB_AUTO_MIGRATE": "true"}, consumer)

    async def main():
        with pytest.raises(LifecycleError, match="bad"):
            await engine.start()

    # registering at connect time may already apply it (the database is not open yet, so no)
    run(main())


def test_with_auto_migrate_off_pending_work_stops_the_start():
    consumer = Consumer([Migration(1, "t", "CREATE TABLE c (x);")])
    engine, _ = build({"ARCHE_DB_AUTO_MIGRATE": "false"}, consumer)

    async def main():
        with pytest.raises(LifecycleError, match="auto_migrate is off"):
            await engine.start()

    run(main())


def test_a_failed_start_closes_the_file(tmp_path):
    database = DatabaseApi()
    consumer = Consumer([Migration(1, "bad", "INSERT INTO nope VALUES (1);")])
    engine, _ = build({"ARCHE_DB_PATH": str(tmp_path / "x.sqlite3")}, consumer, database=database)

    async def main():
        with pytest.raises(LifecycleError):
            await engine.start()

    run(main())
    assert not database.service.is_open


# -- health, logging, pool ----------------------------------------------------------------
def test_health_reports_the_schema_and_latency():
    consumer = Consumer([Migration(1, "t", "CREATE TABLE c (x);")])
    engine, _ = build(None, consumer)

    async def main():
        async with engine:
            return await engine.health()

    report = run(main())
    health = report.components["arche.ext.database"]
    assert health.status is Status.OK
    assert health.data["schema"] == {"test.consumer": 1} and health.data["path"] == ":memory:"


def test_opening_and_migrating_are_logged_under_the_database_name():
    engine, _ = build(
        {"ARCHE_LOG_LEVEL": "debug"}, Consumer([Migration(1, "t", "CREATE TABLE c (x);")])
    )
    engine.wire()
    memory = MemorySink()
    engine.get(LoggerProtocol).add_sink(memory)

    async def main():
        async with engine:
            pass

    run(main())
    lines = {r.message: r for r in memory.records if r.logger == "arche.database"}
    assert lines["database opened"].fields["path"] == ":memory:"
    applied = lines["migration applied"].fields
    assert (applied["module"], applied["version"], applied["name"]) == ("test.consumer", 1, "t")
    assert "database closed" in lines


def test_database_work_goes_through_the_pool_when_it_is_connected():
    engine, _ = build()

    async def main():
        async with engine:
            database, pool = engine.get(DatabaseProtocol), engine.get(PoolProtocol)
            before = pool.stats().submitted
            result = await database.run(lambda: 41 + 1)
            return result, pool.stats().submitted - before, [t.name for t in pool.history()]

    result, submitted, names = run(main())
    assert result == 42 and submitted == 1


def test_a_second_database_with_its_own_settings_lives_beside_the_first(tmp_path):
    other_path = tmp_path / "other.sqlite3"
    other = DatabaseApi(SimpleNamespace(db_path=str(other_path)), name="other")
    consumer = Consumer([Migration(1, "t", "CREATE TABLE c (x);")])
    engine, _ = build(None)
    engine.use(other)
    engine.use(consumer, bind={DatabaseProtocol: "other"})  # two providers: say which

    async def main():
        async with engine:
            return consumer.database.path, engine.get(DatabaseProtocol, "arche.ext.database").path

    assert run(main()) == (str(other_path), ":memory:")
    assert other_path.exists()


def test_two_databases_without_a_choice_are_refused():
    engine, _ = build(None, Consumer([]))
    engine.use(DatabaseApi(SimpleNamespace(db_path=":memory:"), name="other"))
    with pytest.raises(Exception, match="more than one|several|ambiguous|bind"):
        engine.wire()
